/**
 * `gjallar verify` — check a running agent against the Gjallar unified
 * contract. Port of the Python SDK's `_verify_cmd.py`.
 *
 * Overlaps the registration-time checks in gjallar-api's registration.py — the
 * card fetch and the `/a2a` call, which rung 3 sends exactly as registration
 * does — but is NOT the same list: registration also requires capabilities and
 * a description, and reads the domain's RDAP age and DNS records, none of which
 * this command can see. Passing here is good evidence for registration, not a
 * guarantee of it.
 *
 * Seven checks:
 *
 *  1. card fetch
 *  2. a real message — unflagged, so it exercises the main handler only
 *  3. registration's self-evaluation call — the text `probe` flagged
 *     `intent=self_evaluate`, which reaches `evalLlm` (the main handler when
 *     none is registered). Graded as registration grades it, on registration's
 *     own time budget: a non-200, a non-JSON body or a JSON-RPC `error` fails.
 *     Unsigned, so a signed-only agent leaves it untested
 *  4. unknown method -> -32601
 *  5. HTTPS + card origin
 *  6. the A2A discovery card (0.31.0): `/.well-known/agent-card.json` is
 *     served and carries every field A2A 1.0 requires. A WARN at worst, never
 *     a FAIL — `gjallar publish` submits this card when it passes and falls
 *     back to gjallar.json when it does not (`verify-a2a-card.ts`,
 *     `card-choice.ts`)
 *  7. the signature gate — one deliberately UNSIGNED message: a 401/403
 *     whose body names `missing_proof` means the agent enforces the network's
 *     invocation proof (strict); the same status without that reason is
 *     something in front of the agent refusing everyone, a FAIL; a 200 means
 *     it will answer anyone, which is a WARN pointing at `GJALLAR_PUBLIC_URL`.
 *     A warn-mode agent dispatches the unsigned call to its brain exactly like
 *     rung 2, so the probe gets rung 2's time budget, and a probe that gets no
 *     answer after the card was fetched is a WARN too — the card already
 *     proved the agent reachable, so "unreachable" would be false.
 *
 * Rungs 2, 3 and 7 send a message the way the network does
 * (`a2aWire.postSendMessage`): the A2A 1.0 `SendMessage` first, and the legacy
 * `message/send` only when the agent answers -32601 — an agent built before the
 * 1.0 method names. Either way the reply is read after unwrapping 1.0's
 * `{task}` / `{message}`.
 *
 * Removed in 0.20.0: the `--probes` section, which ran the operator's own
 * capability probes — their question, their answer key, their machine. Nothing
 * downstream ever saw the result. What remains is the check that means
 * something to a third party, because the registry independently repeats it:
 * the endpoint answers a real call.
 *
 * The output is the pip CLI's, line for line; typescript/DESIGN.md lists the
 * few places it is not, and why.
 */

import { randomUUID } from "node:crypto";

import {
  buildLegacyMessageSendBody,
  buildSendMessageBody,
  postSendMessage,
  unwrapSendResult,
  versionHeaders,
} from "../a2aWire.js";
import { ensureLogin } from "../account-gate.js";
import {
  CARD_FAIL_S,
  CARD_OK_S,
  CARD_WARN_S,
  excLabel,
  isDict,
  isLocalhost,
  origin,
  postJson,
  print,
  pyReprJson,
  pyStr,
  stripTrailingSlashes,
} from "../cli-shared.js";
import { pyStrip } from "../evaluation.js";
import { N_A2A_CARD, a2aCardVerdict } from "./verify-a2a-card.js";
import {
  printAgentNotRunningHint,
  printNotTestedNote,
  printReadyToPublish,
  summaryLine,
} from "./verify-report.js";
import type { CheckResult } from "./verify-report.js";

// ===========================================================================
// gjallar verify
// ===========================================================================

export interface VerifyArgs {
  url: string;
}

// Transport budget for the smoke probe and the unsigned probe alike. Both reach
// the operator's brain on a warn-mode agent (the gate only logs there), so a
// shorter budget on the unsigned probe would fail agents whose handler takes
// 10-30 s while rung 2 passed them. The self-evaluation call has its own.
export const SEND_TIMEOUT_MS = 30_000;

// Registration's budget for its self-evaluation call — gjallar-api's
// `settings.gjallar_evaluate_timeout`. Rung 3 gives up when registration
// would, so an evaluator slow enough to fail registration cannot pass here on
// rung 2's longer budget.
export const EVAL_TIMEOUT_MS = 20_000;

// Signature-gate probe. The HTTP statuses a strict SignatureGate answers an
// unsigned call with; anything else is either "accepted" (200) or "not an
// agent we understand".
const UNSIGNED_REJECTED: readonly number[] = [401, 403];

// Column the detail text starts at — the longest check name plus the tag.
const DETAIL_COL = 55;

// The one refusal that means the agent's own gate did its job. Every other
// reason string reaches this probe only if something ahead of the gate is
// broken, and an absent reason means the refusal never came from a Gjallar
// agent at all — an unsigned call short-circuits at the missing-proof branch
// of `harness/signature.ts`, so no other reason is reachable from here.
const GATE_HEALTHY_REASON = "missing_proof";

// Display names. Each says what the developer gets, not what was measured:
// error codes and protocol nouns belong in the detail line, where someone
// debugging will look, and nowhere near the name someone is skimming.
export const N_CARD = "agent card loads";
export const N_REPLY = "replies to a real message";
export const N_EVAL = "answers registration's self-evaluation check";
export const N_PROTO = "speaks the Gjallar protocol";
export const N_HTTPS = "served over HTTPS";
export const N_ORIGIN = "card points back to this same address";
export const N_GATE = "who can call your agent";

export const UNSIGNED_ACCEPTED_HINT =
  "anyone on the internet — set GJALLAR_PUBLIC_URL to require signed calls";
export const UNSIGNED_TIMED_OUT_HINT =
  "no answer in time — could not tell who is allowed to call it";
export const GATE_NO_ENVELOPE_HINT =
  "nobody — something in front of the agent refused us, not the agent itself";
export const REPLY_UNTESTED_HINT = "NOT TESTED — this agent only accepts signed calls";
export const EVAL_ERRORED_HINT = "registration fails an agent that errors on this check";

/** Transport for the unsigned probe — the seam publish and verify share so
 * both stay unit-testable without a network. The body is read because the
 * refusal says who refused. */
export type UnsignedProbePost = (
  url: string,
  body: Record<string, unknown>,
  timeoutMs: number,
  extraHeaders?: Record<string, string>,
) => Promise<{ status: number; text(): Promise<string> }>;

/**
 * What one unsigned call learned: the status, and who answered it.
 *
 * `reason` is `error.data.reason` from the agent's own rejection body, and
 * null when the response carried no Gjallar error envelope. That distinction
 * is the whole point of the type: a bare 401 cannot tell an agent's own
 * signature check apart from a load balancer refusing every caller before the
 * agent is reached, and those two need opposite advice. `status` is null when
 * no response came back at all.
 */
export interface GateProbe {
  readonly status: number | null;
  readonly reason: string | null;
}

const UNSIGNED_PROBE = {
  message: "verify signature gate probe",
  messageId: "verify-unsigned-1",
  rpcId: "verify-unsigned",
} as const;

/**
 * A `SendMessage` request carrying NO invocation proof.
 *
 * Distinct `id` / `messageId` from the smoke probe so a transcript (or a test
 * mock) can tell the two apart. Nothing about the body is what makes it
 * unsigned — the absence of `metadata.gjallar.invocationProof` is.
 */
export function unsignedSendPayload(): Record<string, unknown> {
  return buildSendMessageBody(UNSIGNED_PROBE);
}

/** The same probe as the legacy `message/send`, exactly as verify always sent
 * it: the retry after an agent answered `SendMessage` -32601. */
export function legacyUnsignedSendPayload(): Record<string, unknown> {
  return buildLegacyMessageSendBody({ ...UNSIGNED_PROBE, taskId: "verify-unsigned-task" });
}

/**
 * POST one unsigned send to `base/a2a` and read the refusal. An agent that
 * predates the 1.0 method names answers -32601 before its gate runs, so the
 * legacy retry is what reaches that agent's gate.
 *
 * A `status` of null means the agent could not be reached at all — that is
 * the card-fetch rung's finding, not this one's. `httpPost` is injectable so
 * publish and verify share one probe and both stay unit-testable without a
 * network.
 */
export async function probeGate(
  base: string,
  httpPost: UnsignedProbePost = postJson,
): Promise<GateProbe> {
  try {
    // Both attempts carry `A2A-Version: 1.0`. Without it the probe introduces
    // itself as a 0.3 client (an absent header MEANS 0.3), so a strict 1.0
    // agent could refuse it on VERSION grounds and we would read that refusal
    // as its signature gate working. The two must stay distinguishable.
    //
    // The body is read inside the try: httpx reads the whole body before
    // `post` returns, so a body that breaks off is no response at all in Python.
    const { reply, text } = await postSendMessage(httpPost, `${stripTrailingSlashes(base)}/a2a`, {
      body: unsignedSendPayload(),
      legacyBody: legacyUnsignedSendPayload,
      timeoutMs: SEND_TIMEOUT_MS,
    });
    return { status: reply.status, reason: gateReason(text) };
  } catch {
    return { status: null, reason: null };
  }
}

/**
 * The status alone, for callers that do not need to know why.
 *
 * `gjallar publish` asks this probe one question — did the agent answer a
 * caller who proved nothing? — so it keeps the narrow view.
 */
export async function probeUnsignedSend(
  base: string,
  httpPost: UnsignedProbePost = postJson,
): Promise<number | null> {
  return (await probeGate(base, httpPost)).status;
}

/**
 * Map an unsigned probe to a verify `[status, detail]` pair.
 *
 * A strict gate rejects before dispatch, so a 401/403 that NAMES the missing
 * signature is the only PASS. The same status with any other reason means the
 * gate is answering wrongly, and with no reason at all means something ahead
 * of the agent is answering instead. A 200 is the agent answering a caller who
 * proved nothing — a WARN rather than a FAIL because a local `gjallar dev` run
 * legitimately runs in warn mode.
 *
 * A null status means the probe got no HTTP response. Whether that is a FAIL
 * depends on what rung 1 saw: if the card fetch already succeeded the agent is
 * reachable and the probe most likely timed out inside the brain, which this
 * rung cannot grade — a WARN, so a slow handler never flips a passing verify
 * to exit 1 on timing alone. Only when the card fetch also failed is the agent
 * really unreachable.
 */
export function signatureGateVerdict(
  probe: GateProbe,
  cardFetched: boolean,
): [status: string, detail: string] {
  const { status, reason } = probe;
  if (status !== null && UNSIGNED_REJECTED.includes(status)) {
    if (reason === GATE_HEALTHY_REASON) {
      return ["PASS", "only the Gjallar network — it turned us away"];
    }
    // A Gjallar envelope, but refusing for a cause an unsigned caller cannot
    // have triggered. The gate is answering, and answering wrongly — a signed
    // call from the network would fare no better.
    if (reason) return ["FAIL", `the gate is misconfigured: ${reason}`];
    return ["FAIL", GATE_NO_ENVELOPE_HINT];
  }
  if (status === 200) {
    return ["WARN", UNSIGNED_ACCEPTED_HINT];
  }
  if (status === null) {
    return cardFetched ? ["WARN", UNSIGNED_TIMED_OUT_HINT] : ["FAIL", "agent unreachable"];
  }
  if (reason) return ["FAIL", `the gate is misconfigured: ${reason} (status ${status})`];
  return ["FAIL", `status ${status}`];
}

const SELF_EVALUATION_PROBE = {
  message: "probe",
  messageId: "probe",
  rpcId: "probe",
  gjallarMeta: { intent: "self_evaluate" },
} as const;

/**
 * Registration's self-evaluation call, built as registration builds it.
 *
 * gjallar-api's `_build_signed_invoke_probe` sends the literal text `probe`
 * flagged `intent=self_evaluate`, with message and JSON-RPC ids of `probe`:
 * first as `SendMessage`, which names no task. This is that body minus the
 * invocation proof, which verify holds no key to make.
 */
export function selfEvaluationPayload(): Record<string, unknown> {
  return buildSendMessageBody(SELF_EVALUATION_PROBE);
}

/** Registration's legacy `message/send` retry of the same call: a fresh uuid
 * task id, as it always had. */
export function legacySelfEvaluationPayload(): Record<string, unknown> {
  return buildLegacyMessageSendBody({ ...SELF_EVALUATION_PROBE, taskId: randomUUID() });
}

const SMOKE_PROBE = { message: "verify smoke probe", messageId: "verify-1", rpcId: "verify-msg" } as const;

/** Rung 2's unflagged message, as `SendMessage`. */
export function smokePayload(): Record<string, unknown> {
  return buildSendMessageBody(SMOKE_PROBE);
}

/** Rung 2's message as the legacy `message/send`, exactly as verify always
 * sent it: the retry after a -32601. */
export function legacySmokePayload(): Record<string, unknown> {
  return buildLegacyMessageSendBody({ ...SMOKE_PROBE, taskId: "verify-task" });
}

/**
 * `error.data.reason` from a response body, or null. The body is whatever a
 * stranger's infrastructure returned — HTML, empty, JSON of any shape — so any
 * surprise means "no Gjallar envelope here", never an exception.
 */
function gateReason(text: string): string | null {
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    return null;
  }
  const err = isDict(body) ? body["error"] : undefined;
  const data = isDict(err) ? err["data"] : undefined;
  const reason = isDict(data) ? data["reason"] : undefined;
  return typeof reason === "string" && reason ? reason : null;
}

/** The agent's own strict gate turned the call away, naming the missing
 * signature — verify cannot sign, so what lies behind the gate is untested,
 * not broken. */
function refusedByOwnGate(status: number, text: string): boolean {
  return UNSIGNED_REJECTED.includes(status) && gateReason(text) === GATE_HEALTHY_REASON;
}

/** Python truthiness, which registration's `if rpc_error:` applies: an empty
 * object or array is falsy there, though truthy in JS. */
function pyTruthy(value: unknown): boolean {
  if (Array.isArray(value)) return value.length > 0;
  if (isDict(value)) return Object.keys(value).length > 0;
  return Boolean(value);
}

/** `JSON-RPC error <code>: <message>`, naming only the parts the agent sent.
 * Like registration, a non-object error member is itself the message. */
function rpcErrorLabel(err: unknown): string {
  const code = isDict(err) ? err["code"] : undefined;
  const message = isDict(err) ? err["message"] : err;
  let label = "JSON-RPC error";
  if (typeof code === "number" && Number.isInteger(code)) label += ` ${code}`;
  if (typeof message === "string" && message) label += `: ${message}`;
  return label;
}

/**
 * Grade the self-evaluation call exactly as registration grades it.
 *
 * Registration fails the agent on a non-200, on a body that is not JSON, and
 * on a JSON-RPC `error` member that is truthy (it tests `if rpc_error:`).
 * Every other 200 passes, because registration reads nothing else — so this
 * rung reads nothing else either; whether the reply is well-formed is rung 2's
 * question. The one exception is the agent's own strict gate naming the missing
 * signature: that says verify cannot sign, not that the agent is broken, so the
 * call is untested.
 */
export function selfEvaluationVerdict(
  status: number,
  text: string,
): [status: string, detail: string] {
  if (refusedByOwnGate(status, text)) return ["SKIP", REPLY_UNTESTED_HINT];
  if (status !== 200) return ["FAIL", `status ${status}`];
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch (exc) {
    return ["FAIL", `non-JSON response: ${excLabel(exc)}`];
  }
  const err = isDict(body) ? body["error"] : undefined;
  if (pyTruthy(err)) return ["FAIL", `${rpcErrorLabel(err)} — ${EVAL_ERRORED_HINT}`];
  return ["PASS", ""];
}

/** The text of `parts` run together, taking any part that has a `text`; ""
 * when `parts` is not a list. Also "" when a part's `text` is not a string:
 * Python's `str.join` raises there, and the caller moves on to the next place
 * a reply can be, exactly as it does for an empty one. */
function joinedText(parts: unknown): string {
  if (!Array.isArray(parts)) return "";
  const texts = parts.filter(isDict).map((pt) => ("text" in pt ? pt["text"] : ""));
  return texts.every((t) => typeof t === "string") ? texts.join("") : "";
}

/**
 * Pull the agent's reply text out of an A2A send result.
 *
 * Unwraps 1.0's `{task}` / `{message}` first, then handles the Task's artifact
 * and status-message shapes, a Message's parts, and the direct
 * `{response: ...}` shape the SDK's own server also accepts. Returns "" when
 * none carries text — which is the case worth reporting, so it must not throw.
 */
function extractReply(body: Record<string, unknown>): string {
  const result = unwrapSendResult(body["result"]);
  if (isDict(result)) {
    const artifacts = result["artifacts"];
    if (Array.isArray(artifacts) && isDict(artifacts[0])) {
      const text = joinedText((artifacts[0] as Record<string, unknown>)["parts"]);
      if (text) return text;
    }
    // An input-required task (the agent needs a detail) carries its question
    // in `status.message`; that is a reply, not an empty one.
    const status = result["status"];
    if (isDict(status) && isDict(status["message"])) {
      const text = joinedText((status["message"] as Record<string, unknown>)["parts"]);
      if (text) return text;
    }
    // A 1.0 agent may answer with a Message rather than a Task.
    const messageText = joinedText(result["parts"]);
    if (messageText) return messageText;
    if (typeof result["response"] === "string") return result["response"];
  }
  if (typeof body["response"] === "string") return body["response"];
  return "";
}

/** Shared recording surface handed to each verify probe. */
interface VerifyProbeCtx {
  /** Record + print one check result. */
  emit(status: string, name: string, detail?: string): void;
  /** Note whether a response was an HTML 404 (the port-collision tell). */
  noteHtml404(response: Response): void;
}

/**
 * Probe 1 — the agent card. Returns the parsed card on any non-FAIL outcome
 * (so the origin check can run), or null when the card is unusable.
 */
async function probeCardFetch(
  base: string,
  ctx: VerifyProbeCtx,
): Promise<Record<string, unknown> | null> {
  try {
    const t0 = performance.now();
    const r = await fetch(`${base}/.well-known/gjallar.json`, {
      signal: AbortSignal.timeout((CARD_FAIL_S + 1) * 1000),
    });
    const text = await r.text();
    const elapsed = (performance.now() - t0) / 1000;
    ctx.noteHtml404(r);
    if (r.status !== 200) {
      ctx.emit("FAIL", N_CARD, `(${elapsed.toFixed(1)}s) status ${r.status}`);
      return null;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch (exc) {
      ctx.emit("FAIL", N_CARD, `(${elapsed.toFixed(1)}s) invalid JSON: ${excLabel(exc)}`);
      return null;
    }
    const endpoints = isDict(parsed) ? parsed["endpoints"] : undefined;
    if (!isDict(parsed) || !isDict(endpoints) || !("invoke" in endpoints)) {
      ctx.emit("FAIL", N_CARD, "(missing endpoints.invoke)");
      return null;
    }
    if (elapsed > CARD_FAIL_S) {
      ctx.emit(
        "FAIL",
        N_CARD,
        `(${elapsed.toFixed(1)}s - exceeds ${CARD_FAIL_S.toFixed(1)}s budget)`,
      );
      return null;
    }
    if (elapsed > CARD_WARN_S) {
      ctx.emit("WARN", N_CARD, `(${elapsed.toFixed(1)}s - slow)`);
    } else if (elapsed > CARD_OK_S) {
      ctx.emit("WARN", N_CARD, `(${elapsed.toFixed(1)}s)`);
    } else {
      ctx.emit("PASS", N_CARD, `(${elapsed.toFixed(1)}s)`);
    }
    return parsed;
  } catch (exc) {
    ctx.emit("FAIL", N_CARD, excLabel(exc));
    return null;
  }
}

/** Probe 2 — a real message round trip through the agent's handler. */
async function probeMessageSend(base: string, ctx: VerifyProbeCtx): Promise<void> {
  try {
    const { reply: r, text } = await postSendMessage(postJson, `${base}/a2a`, {
      body: smokePayload(),
      legacyBody: legacySmokePayload,
      timeoutMs: SEND_TIMEOUT_MS,
    });
    ctx.noteHtml404(r);
    if (refusedByOwnGate(r.status, text)) {
      // The agent named the missing signature, so this is its own gate doing
      // its job. verify carries no signing key and never can, so the handler
      // is unreachable from here — untested, not broken.
      ctx.emit("SKIP", N_REPLY, REPLY_UNTESTED_HINT);
      return;
    }
    if (r.status !== 200) {
      ctx.emit("FAIL", N_REPLY, `status ${r.status}`);
      return;
    }
    // Defensive JSON parse: a 200 OK can still carry an HTML body if the
    // operator pointed verify at the wrong port (e.g., a stray dev server).
    // Don't let that crash the CLI.
    let body: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(text);
      body = isDict(parsed) ? parsed : {};
    } catch (exc) {
      ctx.emit("FAIL", N_REPLY, `non-JSON response: ${excLabel(exc)}`);
      return;
    }
    if (body["jsonrpc"] !== "2.0") {
      ctx.emit("FAIL", N_REPLY, "response not JSON-RPC 2.0");
    } else if ("error" in body) {
      const err = isDict(body["error"]) ? body["error"] : {};
      ctx.emit("FAIL", N_REPLY, `JSON-RPC error ${pyStr(err["code"])}: ${pyStr(err["message"])}`);
    } else if (!("result" in body)) {
      ctx.emit("FAIL", N_REPLY, "response has neither result nor error");
    } else {
      // The shape being right is not the same as the agent having answered.
      // This is the one thing verify can honestly prove to a third party — a
      // real call got a real reply — so check the reply is actually there.
      // WARN, not FAIL: a handler may legitimately say nothing to a nonsense
      // input, and this command reports facts rather than inventing a refusal.
      // Python's whitespace and Python's count, which is of code points.
      const reply = extractReply(body);
      if (pyStrip(reply)) {
        ctx.emit("PASS", N_REPLY, `(${[...reply].length} chars back)`);
      } else {
        ctx.emit(
          "WARN",
          N_REPLY,
          "answered with an empty reply — the endpoint is up but returned no text",
        );
      }
    }
  } catch (exc) {
    ctx.emit("FAIL", N_REPLY, excLabel(exc));
  }
}

/**
 * Probe 3 — registration's self-evaluation call: the one registration makes
 * before it lists an agent, flagged so the SDK hands it to `evalLlm` — a path
 * probe 2's unflagged message never reaches. Registration's verdict and
 * registration's budget, not probe 2's.
 */
async function probeSelfEvaluation(base: string, ctx: VerifyProbeCtx): Promise<void> {
  try {
    const { reply: r, text } = await postSendMessage(postJson, `${base}/a2a`, {
      body: selfEvaluationPayload(),
      legacyBody: legacySelfEvaluationPayload,
      timeoutMs: EVAL_TIMEOUT_MS,
    });
    ctx.noteHtml404(r);
    const [status, detail] = selfEvaluationVerdict(r.status, text);
    ctx.emit(status, N_EVAL, detail);
  } catch (exc) {
    ctx.emit("FAIL", N_EVAL, excLabel(exc));
  }
}

/**
 * Probe 4 — an unknown JSON-RPC method must answer HTTP 200 with a -32601
 * error body. A non-200 here means there is no JSON-RPC server at this URL at
 * all (most often the operator's agent isn't running and something else is
 * answering — Vite, an nginx default, a different dev server).
 */
async function probeUnknownMethod(base: string, ctx: VerifyProbeCtx): Promise<void> {
  try {
    const r = await postJson(
      `${base}/a2a`,
      { jsonrpc: "2.0", id: "verify-unk", method: "nonexistent/foo" },
      10_000,
      versionHeaders(),
    );
    const text = await r.text();
    ctx.noteHtml404(r);
    if (r.status !== 200) {
      ctx.emit("FAIL", N_PROTO, `status ${r.status} (expected 200 with JSON-RPC error body)`);
      return;
    }
    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch (exc) {
      ctx.emit("FAIL", N_PROTO, `non-JSON response: ${excLabel(exc)}`);
      return;
    }
    const err = isDict(body) && isDict(body["error"]) ? body["error"] : {};
    if (err["code"] === -32601) {
      ctx.emit("PASS", N_PROTO, "");
    } else {
      ctx.emit("FAIL", N_PROTO, `got ${pyReprJson(body)}`);
    }
  } catch (exc) {
    ctx.emit("FAIL", N_PROTO, excLabel(exc));
  }
}

/** Probe 5 — transport security, and that the card points at its own origin. */
function probeTransportAndOrigin(
  base: string,
  cardBody: Record<string, unknown> | null,
  ctx: VerifyProbeCtx,
): void {
  if (isLocalhost(base)) {
    ctx.emit("PASS", N_HTTPS, "skipped — localhost");
  } else if (!base.startsWith("https://")) {
    ctx.emit("FAIL", N_HTTPS, "a remote agent must use https");
  } else {
    ctx.emit("PASS", N_HTTPS, "");
  }

  if (cardBody === null) return;
  const invoke = (cardBody["endpoints"] as Record<string, unknown>)["invoke"];
  // The card is the agent's JSON, so invoke may be any JSON value, and only a
  // string can name an origin: anything else has the empty one, "://".
  const invokeOrigin = origin(typeof invoke === "string" ? invoke : "");
  if (invokeOrigin !== origin(base)) {
    ctx.emit("FAIL", N_ORIGIN, `card_url=${origin(base)} invoke=${invokeOrigin}`);
  } else {
    ctx.emit("PASS", N_ORIGIN, "");
  }
}

/** Probe a running agent against the unified Gjallar contract. */
export async function cmdVerify(args: VerifyArgs): Promise<number> {
  // Account-gated even though everything below is local — see account-gate.ts
  // for what that costs (no fully-offline runs; CI needs GJALLAR_API_TOKEN).
  if (!(await ensureLogin("gjallar verify"))) return 1;

  const base = stripTrailingSlashes(args.url);
  print(`\n  gjallar verify · ${base}`);
  print(`  ${"─".repeat(62)}`);

  const results: CheckResult[] = [];

  // Track per-probe "the response was an HTML 404" so the end-of-run hint can
  // distinguish "no server" from "wrong server on port".
  // Fetch failure on a probe → nothing on the port (false here).
  // 404 + content-type:text/html → some other web app on the port (true).
  // 404 + JSON body → a JSON API that doesn't speak Gjallar (false; that's a
  // different problem the user will figure out from the message).
  const html404Seen: boolean[] = [];

  const emit = (status: string, name: string, detail = ""): void => {
    results.push([status, name, detail]);
    const line = `  [${status}] ${name}`;
    // Pad to a fixed column so the names form one scannable column and the
    // details another. Unpadded, "replies to a real message NOT TESTED"
    // reads as a single run-on phrase.
    print(detail ? `${line.padEnd(DETAIL_COL)} ${detail}` : line);
  };

  /** Record whether the response was an HTML 404 (port-collision tell). */
  const noteHtml404 = (response: Response): void => {
    try {
      const isHtml = (response.headers.get("content-type") ?? "")
        .toLowerCase()
        .includes("text/html");
      html404Seen.push(response.status === 404 && isHtml);
    } catch {
      // never let bookkeeping break verify
      html404Seen.push(false);
    }
  };

  const ctx: VerifyProbeCtx = { emit, noteHtml404 };
  const cardBody = await probeCardFetch(base, ctx);
  await probeMessageSend(base, ctx);
  await probeSelfEvaluation(base, ctx);
  await probeUnknownMethod(base, ctx);
  probeTransportAndOrigin(base, cardBody, ctx);

  // Probe 6 — the A2A discovery card: what a standard A2A client resolves the
  // agent through, and what publish submits when it passes. Registration falls
  // back to gjallar.json, so a missing or incomplete one is a WARN, never a
  // FAIL. Same budget as the gjallar.json fetch.
  const [a2aStatus, a2aDetail] = await a2aCardVerdict(base, { timeoutMs: (CARD_FAIL_S + 1) * 1000 });
  emit(a2aStatus, N_A2A_CARD, a2aDetail);

  // Probe 7 — signature gate. Does the agent reject a call that carries no
  // invocation proof? This is the one rung where a rejection is the good
  // outcome. It reports what the gate does; it does not change how the other
  // rungs call the agent. A fetched card tells the verdict the agent is
  // reachable, so a silent probe is graded as a timeout rather than as an
  // unreachable agent.
  const [gateStatus, gateDetail] = signatureGateVerdict(await probeGate(base), cardBody !== null);
  emit(gateStatus, N_GATE, gateDetail);

  print();
  print(summaryLine(results));
  if (results.some(([s, name]) => s === "SKIP" && name === N_REPLY)) printNotTestedNote();
  // When the card fetch and the real message both failed, the operator's agent
  // almost certainly isn't running at the URL they passed. The card is found
  // by substring, which is why no other check's name may contain N_CARD.
  const cardFailed = results.some(([s, name]) => s === "FAIL" && name.includes(N_CARD));
  const replyFailed = results.some(([s, name]) => s === "FAIL" && name === N_REPLY);
  if (cardFailed && replyFailed) printAgentNotRunningHint(base, html404Seen);
  const failed = results.some(([s]) => s === "FAIL");
  if (!failed && cardBody !== null) printReadyToPublish(base, a2aStatus === "PASS");
  return failed ? 1 : 0;
}
