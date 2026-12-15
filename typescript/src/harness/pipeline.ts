/**
 * The ordered guard pipeline bound to an agent + config (Python:
 * `gjallar.harness.compose`). Order: Size → Rate(unsigned) → Signature →
 * Rate(signed) → Input → handler → Output.
 */

import type { GuardContext, HarnessConfig, AgentContextLike } from "./config.js";
import {
  GJALLAR_EVAL_BUCKET,
  GJALLAR_TASK_BUCKET,
  IP_BUCKET,
  InputGuard,
  OutputGuard,
  RateLimitGuard,
  SizeLimitGuard,
} from "./guards.js";
import { SignatureGate } from "./signature.js";
import { AgentRefusal, HarnessReject } from "./errors.js";
import { TaskHealthMonitor, answerWhileTripped, errorName } from "./taskHealth.js";
import { NeedInput, clearRecordedError, parseMarked, takeRecorded, withInstruction, withoutInstruction } from "../needs.js";
import { noticeText, withNotice } from "../notice.js";
import { runWithSignatureVerdict } from "../guard.js";
import { runOnlyOnAVerifiedCall } from "../history.js";
import { logger } from "../logger.js";
import type { SignatureGateDeps } from "./signature.js";

/**
 * The slice of `GjallarAgent` the pipeline needs (structural — agent.ts is
 * owned by another module). `evalHandler` mirrors Python's
 * `agent._eval_handler is not None` dispatch check: null/undefined means the
 * agent has no dedicated eval handler and eval probes fall through to
 * `handleInvoke`.
 */
export interface PipelineAgent {
  readonly evalHandler?: unknown;
  handleInvoke(
    message: string,
    ctx: AgentContextLike | null,
  ): string | NeedInput | Promise<string | NeedInput>;
  handleEvalInvoke(
    message: string,
    ctx: AgentContextLike | null,
  ): string | NeedInput | Promise<string | NeedInput>;
}

/**
 * Whether Gjallar's question goes to the agent's eval handler: the one rule
 * the pipeline routes by and the server picks the question's slots by
 * (server.ts `dispatchLimiter`). If the two ever disagreed, a handler that
 * must not run twice at once could answer a question from the evaluator's
 * slots while it runs a task. Loose `!= null`: plain JavaScript may register
 * `undefined`.
 */
export function routesToEvaluator(
  agent: Pick<PipelineAgent, "evalHandler">,
  isEval: boolean,
): boolean {
  return isEval && agent.evalHandler != null;
}

export interface PipelineCallArgs {
  readonly message: string;
  readonly ctx: AgentContextLike | null;
  readonly clientIp: string;
  readonly gjallarMeta: Record<string, unknown>;
  readonly requestId: string;
}

export interface PipelineAdmitArgs extends PipelineCallArgs {
  readonly isEval: boolean;
}

export interface PipelineRunArgs extends PipelineAdmitArgs {
  /**
   * `admit`'s verdict for this call, from a caller that already ran it (the
   * server). Omitted, `run` admits the call itself.
   */
  readonly verified?: boolean;
  /**
   * @deprecated Since `admit`: pass `verified` instead. Kept for callers that
   * pair it with `checkCheap`, as before: `run` skips the size and rate
   * guards (`checkCheap` charged the call to its IP) and still verifies the
   * proof. Warns once per pipeline.
   */
  readonly skipCheapGuards?: boolean;
}

export interface HarnessPipeline {
  /**
   * @deprecated Since `admit`, which the server calls instead. The size guard
   * and an IP rate charge for every call, signed or not. Still required, as
   * before `admit`, so callers of `composePipeline(...).checkCheap` compile.
   */
  checkCheap(args: PipelineCallArgs): void;
  /**
   * The SDK's guards, in order (Size, Rate(unsigned), Signature,
   * Rate(signed)): true only when the call's proof was verified. A verified
   * call is charged to Gjallar's bucket for its kind, every other call to
   * its IP's bucket, refused or not. The server runs this before the call
   * waits for a handler slot, so floods, junk proofs and a verified call over
   * its budget are all answered without queuing behind running tasks.
   * Optional on a pipeline written before it existed: the server then leaves
   * admission to `run`.
   */
  admit?(args: PipelineAdmitArgs): Promise<boolean>;
  run(args: PipelineRunArgs): Promise<string | NeedInput>;
}

/** Test seams: `SignatureGate`'s resolver (mirrors the Python tests' monkeypatch
 * of `gjallar.signing.resolve_issuer_keys`), plus the monotonic seconds task
 * health reads (Python: `compose(..., clock=...)`). */
export type PipelineDeps = Pick<SignatureGateDeps, "resolveIssuerKey"> & { readonly clock?: () => number };

/**
 * Build the ordered guard pipeline bound to an agent + config.
 *
 * Returns an object exposing `admit(...)` (the SDK's guards) and `run(...)`
 * (admission unless given its verdict, then the agent's own code). They throw
 * `HarnessReject` on a guard failure and `AgentRefusal` when the agent's own
 * code throws one.
 * Other exceptions from the agent's code are NOT swallowed here — they
 * propagate to the server's existing sanitized error handling (class name
 * only, no payload leakage), which correctly signals failure to the
 * orchestrator instead of masquerading a crash as a completed task.
 */
export function composePipeline(
  agent: PipelineAgent,
  cfg: HarnessConfig,
  deps: PipelineDeps = {},
): HarnessPipeline {
  const size = new SizeLimitGuard(cfg);
  const rate = new RateLimitGuard(cfg);
  // The task-health clock stays out of the gate, as in Python's compose().
  const sig = new SignatureGate(cfg, agent, { resolveIssuerKey: deps.resolveIssuerKey });
  const inp = new InputGuard(cfg);
  const out = new OutputGuard(cfg);
  const health =
    cfg.taskHealth === null ? null : new TaskHealthMonitor(cfg.taskHealth, deps.clock);

  // A need is not a reply to filter or cap — it was bounded when it was
  // built — and one recorded through the tool form outranks whatever the
  // model wrote after calling it.
  const finish = (reply: string | NeedInput, textProtocol: boolean): string | NeedInput => {
    let candidate = reply instanceof NeedInput ? reply : null;
    if (candidate === null && textProtocol && typeof reply === "string") {
      // What the SDK added to the message is not the agent's own words.
      reply = withoutInstruction(reply);
      // A malformed marker cannot hide behind an earlier recorded valid call.
      candidate = parseMarked(reply);
    }
    // A newly constructed, actually returned need can repair an error. Merely
    // validating another helper call, or returning a stale need, cannot.
    if (candidate !== null) clearRecordedError(candidate);
    const recorded = takeRecorded();
    if (recorded !== null) return recorded;
    if (candidate !== null) return candidate;
    return out.apply(reply as string);
  };

  const makeCtx = (args: PipelineCallArgs): GuardContext => ({
    message: args.message,
    agentContext: args.ctx,
    clientIp: args.clientIp,
    gjallarMeta: args.gjallarMeta,
    requestId: args.requestId,
  });

  /** The agent's own code, after the SDK's guards: input, recall, handler, output. */
  const agentCode = async (ctx: GuardContext, args: PipelineRunArgs): Promise<string | NeedInput> => {
    ctx.message = inp.apply(ctx);
    // Automatic cross-session memory (L3): when the network granted recall
    // (the customer consented), retrieve the relevant past memory and
    // prepend it so the agent "just knows" — no history.recall() call in
    // the handler. Skipped for eval probes (routing-only, not a real
    // customer turn) and best-effort (a recall failure never breaks it).
    if (cfg.autoRecall && !args.isEval) {
      // history.ts is owned by another module (see DESIGN.md); resolved
      // lazily to mirror Python's in-function `from gjallar import history`.
      const history = (await import("../history.js")) as unknown as {
        recallContext(query: string): string | Promise<string>;
      };
      const block = await history.recallContext(ctx.message);
      if (block) {
        ctx.message = `${block}\n\n${ctx.message}`;
      }
    }
    // Who sent it, first of all: above the recalled memory too. Not on an
    // eval probe, which carries its own instructions.
    const notice = noticeText(cfg.gjallarNotice);
    if (notice && !args.isEval) ctx.message = withNotice(ctx.message, notice);
    // The text protocol: any model, no tool wired. Not on an eval probe,
    // which is routing-only and must never ask for anything.
    const textProtocol = Boolean(cfg.autoNeeds) && !args.isEval;
    if (textProtocol) ctx.message = withInstruction(ctx.message);
    const reply = routesToEvaluator(agent, args.isEval)
      ? await agent.handleEvalInvoke(ctx.message, args.ctx)
      : await agent.handleInvoke(ctx.message, args.ctx);
    return finish(reply, textProtocol);
  };

  /**
   * A HarnessReject thrown by the agent's own code is the agent refusing, not
   * a guard: it leaves as an AgentRefusal, so no agent code can answer with a
   * guard's status.
   */
  const answer = async (ctx: GuardContext, args: PipelineRunArgs): Promise<string | NeedInput> => {
    try {
      return await agentCode(ctx, args);
    } catch (e) {
      if (e instanceof HarnessReject) throw AgentRefusal.of(e, args.requestId);
      throw e;
    }
  };

  /**
   * Run a task, telling task health how it went. Everything the agent's own
   * code does counts, from the first input validator to the last output
   * filter: a refusal, a crash and a blank reply alike.
   */
  const runTask = async (
    monitor: TaskHealthMonitor,
    ctx: GuardContext,
    args: PipelineRunArgs,
  ): Promise<string | NeedInput> => {
    const startedAt = monitor.now();
    let result: string | NeedInput;
    try {
      result = await answer(ctx, args);
    } catch (e) {
      monitor.failed({ startedAt, conversation: args.ctx?.contextId ?? "", error: errorName(e) });
      throw e;
    }
    monitor.succeeded({ startedAt });
    return result;
  };

  /** Everything after the signature gate: task health, then the agent's code. */
  const afterSignature = async (ctx: GuardContext, args: PipelineRunArgs): Promise<string | NeedInput> => {
    // Task health: while this agent's recent tasks keep failing, the
    // question is answered here — the decline, or RecentTasksFailed for
    // registration's probe — and reaches neither evalLlm nor the handler.
    // It is answered before input validators run, on the text as it came off
    // the wire: the answer uses none of the text but the probe word, and a
    // validator that threw, hid the probe or rewrote a question into it would
    // turn the decline into an error, which Gjallar reads as "yes".
    if (args.isEval && health !== null && health.declining()) {
      return answerWhileTripped(args.message);
    }
    if (args.isEval || health === null) return answer(ctx, args);
    return runTask(health, ctx, args);
  };

  /**
   * `check`'s verdict on the call. A call it refuses is charged to the
   * caller's IP bucket first, so a bad proof never skips rate limiting: once
   * that bucket is drained the answer is 429, not 401.
   */
  async function chargedToIpWhenRefused(
    check: (ctx: GuardContext) => boolean | Promise<boolean>,
    ctx: GuardContext,
  ): Promise<boolean> {
    try {
      return await check(ctx);
    } catch (e) {
      if (e instanceof HarnessReject) rate.check(ctx, IP_BUCKET);
      throw e;
    }
  }

  /**
   * Admission: Size, Rate(unsigned), Signature, Rate(signed). The proof's
   * shape is checked before anything is resolved, so junk is shed before any
   * key lookup; a verified call is charged to Gjallar's bucket for its kind,
   * by what Gjallar asked, whoever answers it.
   */
  async function admit(args: PipelineAdmitArgs): Promise<boolean> {
    const ctx = makeCtx(args);
    size.check(ctx);
    if (!(await chargedToIpWhenRefused((c) => sig.checkShape(c), ctx))) {
      rate.check(ctx, IP_BUCKET);
      return false;
    }
    const verified = await chargedToIpWhenRefused((c) => sig.check(c), ctx);
    const bucket = !verified ? IP_BUCKET : args.isEval ? GJALLAR_EVAL_BUCKET : GJALLAR_TASK_BUCKET;
    rate.check(ctx, bucket);
    return verified;
  }

  let warnedSkipCheapGuards = false;

  /** `run`'s verdict on the call: given, admitted here, or (deprecated)
   * verified after a `checkCheap` the caller already ran. */
  async function verdict(args: PipelineRunArgs): Promise<boolean> {
    if (args.verified !== undefined) return args.verified;
    if (!args.skipCheapGuards) return admit(args);
    if (!warnedSkipCheapGuards) {
      warnedSkipCheapGuards = true;
      logger.warning(
        "skipCheapGuards is deprecated: call admit() before run() and pass its verdict as " +
          "run({verified}), so a verified Gjallar call is charged to Gjallar's own rate bucket",
      );
    }
    return sig.check(makeCtx(args));
  }

  return {
    checkCheap(args: PipelineCallArgs): void {
      const ctx = makeCtx(args);
      size.check(ctx);
      rate.check(ctx, IP_BUCKET);
    },

    admit,

    async run(args: PipelineRunArgs): Promise<string | NeedInput> {
      // The SDK's guards first, before any handler/LLM cost: a guard throws
      // HarnessReject, which the server maps to a what/why/fix envelope.
      // `verified` is `admit`'s verdict for a caller that already ran it (the
      // server), so no call is charged twice.
      const verified = await verdict(args);
      const ctx = makeCtx(args);
      // Guarded tools act only on a verified call, and only with a consent
      // receipt verified here with the gate's own issuer key (guard.ts).
      return runWithSignatureVerdict(
        {
          verified,
          gjallarMeta: args.gjallarMeta,
          issuerDid: cfg.issuerDid,
          agentDid: sig.agentDid(),
          issuerKeys: () => sig.issuerKeys(),
        },
        // The history and recall callback is the network's to grant, so an
        // unverified call does not get it either (history.ts).
        () => runOnlyOnAVerifiedCall(verified, () => afterSignature(ctx, args)),
      );
    },
  };
}
