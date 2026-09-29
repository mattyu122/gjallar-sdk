/**
 * The ordered guard pipeline bound to an agent + config (Python:
 * `gjallar.harness.compose`). Order: Size → Rate → Signature → Input →
 * handler → Output.
 */

import type { GuardContext, HarnessConfig, AgentContextLike } from "./config.js";
import { InputGuard, OutputGuard, RateLimitGuard, SizeLimitGuard } from "./guards.js";
import { SignatureGate } from "./signature.js";
import { NeedInput, parseMarked, takeRecorded, withInstruction } from "../needs.js";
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

export interface PipelineRunArgs extends PipelineCallArgs {
  readonly isEval: boolean;
  readonly skipCheapGuards?: boolean;
}

export interface HarnessPipeline {
  /**
   * Size + rate guards only — microsecond-cheap and safe to call on the event
   * loop.
   *
   * The server runs this INLINE before parking the request in the handler
   * concurrency limiter's queue. Run inside a limiter slot instead, these
   * rejects would queue (buffered body and all) behind saturated long-running
   * handler slots — the flood the rate limiter exists to shed would instead
   * accumulate unboundedly in the limiter's FIFO.
   */
  checkCheap(args: PipelineCallArgs): void;
  run(args: PipelineRunArgs): Promise<string | NeedInput>;
}

/** Test seam forwarded to `SignatureGate` (mirrors the Python tests'
 * monkeypatch of `gjallar.signing.resolve_issuer_key`). */
export type PipelineDeps = SignatureGateDeps;

/**
 * Build the ordered guard pipeline bound to an agent + config.
 *
 * Returns an object exposing `run(...)` that throws `HarnessReject` on a
 * guard failure. Handler exceptions are NOT swallowed here — they propagate
 * to the server's existing sanitized error handling (class name only, no
 * payload leakage), which correctly signals failure to the orchestrator
 * instead of masquerading a crash as a completed task.
 */
export function composePipeline(
  agent: PipelineAgent,
  cfg: HarnessConfig,
  deps: PipelineDeps = {},
): HarnessPipeline {
  const size = new SizeLimitGuard(cfg);
  const rate = new RateLimitGuard(cfg);
  const sig = new SignatureGate(cfg, agent, deps);
  const inp = new InputGuard(cfg);
  const out = new OutputGuard(cfg);

  const makeCtx = (args: PipelineCallArgs): GuardContext => ({
    message: args.message,
    agentContext: args.ctx,
    clientIp: args.clientIp,
    gjallarMeta: args.gjallarMeta,
    requestId: args.requestId,
  });

  return {
    checkCheap(args: PipelineCallArgs): void {
      const ctx = makeCtx(args);
      size.check(ctx);
      rate.check(ctx);
    },

    async run(args: PipelineRunArgs): Promise<string | NeedInput> {
      const ctx = makeCtx(args);
      // Cheap rejects first, then crypto, before any handler/LLM cost. A
      // guard throws HarnessReject, which the server maps to a what/why/fix
      // envelope. `skipCheapGuards: true` is for callers that already ran
      // `checkCheap` inline (the server) — the rate guard counts each check,
      // so running it twice would double-bill the IP.
      if (!args.skipCheapGuards) {
        size.check(ctx);
        rate.check(ctx);
      }
      await sig.check(ctx);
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
      // The text protocol: any model, no tool wired. Not on an eval probe,
      // which is routing-only and must never ask for anything.
      const textProtocol = cfg.autoNeeds && !args.isEval;
      if (textProtocol) ctx.message = withInstruction(ctx.message);
      const reply = routesToEvaluator(agent, args.isEval)
        ? await agent.handleEvalInvoke(ctx.message, args.ctx)
        : await agent.handleInvoke(ctx.message, args.ctx);
      // A need is not a reply to filter or cap — it was bounded when it was
      // built — and one recorded through the tool form outranks whatever the
      // model wrote after calling it.
      const recorded = takeRecorded();
      if (recorded !== null) return recorded;
      if (reply instanceof NeedInput) return reply;
      if (textProtocol) {
        const marked = parseMarked(reply);
        if (marked !== null) return marked;
      }
      return out.apply(reply);
    },
  };
}
