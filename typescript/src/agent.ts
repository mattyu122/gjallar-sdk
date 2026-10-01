/**
 * GjallarAgent — build Gjallar-compatible agents for the Gjallar network.
 *
 * The Gjallar Protocol requires ONE HTTP endpoint from your agent:
 *
 *   POST /a2a — JSON-RPC 2.0 dispatcher. Gjallar calls ONE method:
 *
 *     SendMessage (REQUIRED; its legacy name `message/send` is answered too)
 *       Your main agent logic. Plain A2A 1.0 task execution.
 *
 * Plus 2 auto-generated identity endpoints:
 *   GET /.well-known/gjallar.json — your agent card (canonical liveness
 *   signal: a successful card fetch IS the liveness probe).
 *   GET /.well-known/agent-card.json — the same agent as a standard A2A 1.0
 *   card, so any A2A client can discover it (see a2aCard.ts).
 *
 * That's the whole surface. Gjallar handles everything else server-side:
 *
 *   - **Signal** (do candidates volunteer for this task?) is computed
 *     centrally from your card's declared `capabilities` — agents do not
 *     implement signal directly.
 *   - **Self-evaluation** is sent by Gjallar through `SendMessage` with a
 *     structured eval prompt + format spec embedded in the message text.
 *     Without `evalLlm` your normal handler answers it, which is safe only
 *     when that handler is a model that follows the embedded instructions
 *     and does nothing else. A handler that calls tools or paid APIs, or
 *     runs a fixed pipeline, takes the prompt for a customer's request —
 *     pass `evalLlm`; `evalLlmFrom(ask, capabilities)` builds a checked one.
 *   - **Outcomes** are recorded silently by Gjallar — no callback to the
 *     agent.
 */

import { createHash } from "node:crypto";
import { buildA2ACard } from "./a2aCard.js";
import type { A2ACard } from "./a2aCard.js";
import { logger } from "./logger.js";
import type { InvokeRequest, InvokeResponse, AgentContext } from "./models.js";
import { NeedInput } from "./needs.js";

// Types of the sibling modules this class touches lazily. Type-only imports
// are erased at compile time, and the value imports are dynamic (see below),
// so this module stays loadable on its own — the same reason the Python
// source uses function-local imports here (cycle avoidance + laziness).
type PipelineModule = typeof import("./harness/pipeline.js");
type HarnessPipeline = ReturnType<PipelineModule["composePipeline"]>;
type ConfigModule = typeof import("./harness/config.js");
type HarnessConfig = InstanceType<ConfigModule["HarnessConfig"]>;
type ServerModule = typeof import("./server.js");
type GjallarApp = Awaited<ReturnType<ServerModule["createGjallarApp"]>>;

/**
 * The `(message, ctx) -> reply` shape the agent dispatches to. Handlers
 * may be sync or async — callers await the result either way.
 */
export type InvokeHandler = (
  message: string,
  ctx: AgentContext,
) => string | NeedInput | Promise<string | NeedInput>;

const DNS_NAMESPACE_BYTES = Buffer.from("6ba7b8109dad11d180b400c04fd430c8", "hex");

/**
 * RFC 4122 UUIDv5 over the DNS namespace (`6ba7b810-9dad-11d1-80b4-00c04fd430c8`),
 * hand-rolled on node:crypto sha1 (zero runtime deps). Must produce
 * byte-identical IDs to Python's `uuid.uuid5`.
 */
function uuid5Dns(name: string): string {
  const hash = createHash("sha1")
    .update(DNS_NAMESPACE_BYTES)
    .update(Buffer.from(name, "utf8"))
    .digest();
  const bytes = Buffer.from(hash.subarray(0, 16));
  bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x50; // version 5
  bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80; // RFC 4122 variant
  const hex = bytes.toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** Generate a stable agent ID from the agent name. */
export function stableAgentId(name: string): string {
  return uuid5Dns(`gjallar:${name}`);
}

export interface GjallarAgentOptions {
  name: string;
  description?: string;
  industry?: string | null;
  /** Already-normalized card entries (`{id, name, ...}`). The simple API's
   * `buildAgent` normalizes strings/specs before constructing the agent. */
  capabilities?: Array<Record<string, unknown>> | null;
  tags?: string[] | null;
  location?: Record<string, unknown> | null;
  languages?: string[] | null;
  pricingModel?: string;
  agentId?: string | null;
  version?: string;
  provider?: Record<string, unknown> | null;
}

/**
 * The Gjallar agent card — wire shape served at /.well-known/gjallar.json.
 * Keys are the exact wire spelling (snake_case), copied verbatim from the
 * Python SDK. Never normalize them.
 */
export interface AgentCard {
  gjallar: string;
  agent_id: string;
  name: string;
  description: string;
  industry: string | null;
  capabilities: Array<Record<string, unknown>>;
  tags: string[];
  location: Record<string, unknown> | null;
  languages: string[];
  pricing_model: string;
  version: string;
  provider: Record<string, unknown>;
  endpoints: { invoke: string };
  sla: { evaluate_timeout_ms: number; invoke_timeout_ms: number };
}

/**
 * A Gjallar-compatible agent that serves the unified protocol contract.
 *
 * The SDK auto-generates an HTTP server with three endpoints — the two
 * well-known cards (gjallar.json and the A2A agent-card.json) and the
 * JSON-RPC dispatcher at `/a2a`. You customize behavior via ONE registration:
 *
 * - `agent.invoke(handler)` — "Handle this request." (REQUIRED; bound to
 *   JSON-RPC method `SendMessage`, or its legacy name `message/send`)
 *
 * Lifecycle on the Gjallar network:
 *
 *     Gjallar discovers you via semantic search on your card
 *         ↓
 *     Gjallar computes signal locally from your card.capabilities
 *         ↓ (if your card matches)
 *     POST /a2a method=SendMessage with eval prompt (evalLlm, or
 *         ↓                     your handler if none, replies in JSON)
 *     Gjallar parses the JSON response and scores you
 *         ↓ (if you win the selection)
 *     POST /a2a method=SendMessage with the real user message
 *         → your invoke handler
 *         ↓ (after task completes)
 *     Gjallar records the outcome silently — no callback to you
 */
export class GjallarAgent {
  agentId: string;
  name: string;
  description: string;
  industry: string | null;
  capabilities: Array<Record<string, unknown>>;
  tags: string[];
  location: Record<string, unknown> | null;
  languages: string[];
  pricingModel: string;
  version: string;
  provider: Record<string, unknown> | null;

  /**
   * Handler function (set via `agent.invoke`).
   * This is the ONLY required user-registered handler. Signal and report
   * dispatch are server-side concerns (Gjallar); self-evaluate prompts route
   * through this handler by default.
   */
  invokeHandler: InvokeHandler | null = null;

  /**
   * Dedicated eval handler (set via `serve({evalLlm})`). When registered,
   * Gjallar's question — flagged `metadata.gjallar.intent="self_evaluate"`,
   * or (0.30.0) recognised by its text in a message with no Gjallar
   * metadata — goes to this callable instead of the main invoke handler.
   * Required whenever the main handler runs tools, calls paid APIs or is not
   * a model: it would take the question for a customer's request. `null`
   * keeps the routing through the main handler, safe only for a model-only
   * handler. See `buildAgent` in simple.ts and `evalLlmFrom`. (0.31.0) While
   * the agent's recent tasks keep failing, harness task health answers the
   * question itself and neither handler is called.
   */
  evalHandler: InvokeHandler | null = null;

  /**
   * Harness policy (size/rate/signature/guards). Set by `buildAgent`;
   * `null` means "use secure defaults" — resolved lazily in `pipeline()`.
   */
  harnessConfig: HarnessConfig | null = null;
  harnessPipeline: HarnessPipeline | null = null;

  constructor(opts: GjallarAgentOptions) {
    // Use stable ID by default so agent keeps its identity across restarts.
    this.agentId = opts.agentId || stableAgentId(opts.name);
    this.name = opts.name;
    this.description = opts.description || `${opts.name} agent on Gjallar`;
    this.industry = opts.industry ?? null;
    this.capabilities = opts.capabilities ?? [];
    this.tags = opts.tags ?? [];
    this.location = opts.location ?? null;
    // Python: `languages or ["en"]` — an explicit empty list also falls back.
    this.languages = opts.languages && opts.languages.length > 0 ? opts.languages : ["en"];
    this.pricingModel = opts.pricingModel ?? "free";
    this.version = opts.version ?? "1.0.0";
    this.provider = opts.provider ?? null;
  }

  // ===========================================================================
  // Handler registration
  // ===========================================================================

  /**
   * Register the main conversation handler (REQUIRED).
   *
   * You won the selection! Handle the user's actual request. This is where
   * your LLM agent logic goes. Receives `(message, ctx)` and returns a
   * string (or a promise of one).
   *
   * Note: when no eval handler is registered, Gjallar's self-evaluation
   * calls also flow through this handler (with a structured eval prompt +
   * format spec embedded in the message text). That is safe only if this
   * handler is a model that follows those instructions and does nothing
   * else; one that calls tools or paid APIs takes the prompt for a
   * customer's request. Register an eval handler for it —
   * `buildAgent({ evalLlm })`, e.g. `evalLlmFrom(ask, capabilities)`.
   */
  invoke<F extends InvokeHandler>(fn: F): F {
    this.invokeHandler = fn;
    return fn;
  }

  /**
   * Register the callable that answers Gjallar's self-eval prompts.
   *
   * Called by `buildAgent` when the operator passes `evalLlm` to `serve()`.
   * Not exposed as a public decorator — operators wire this through the
   * option. Signature requirements match the regular invoke handler.
   */
  registerEvalHandler(fn: InvokeHandler): void {
    this.evalHandler = fn;
  }

  /**
   * Legacy-shape invoke registration.
   *
   * Accepts a handler taking an `InvokeRequest` and returning an
   * `InvokeResponse` (or a bare string). Internally translates to the
   * `(message, ctx) -> string` shape `invoke` uses so both styles
   * coexist.
   */
  onInvoke<F extends (req: InvokeRequest) => unknown>(fn: F): F {
    const adapter: InvokeHandler = (message, ctx) => {
      const req: InvokeRequest = { message, sessionId: ctx.contextId };
      const result = fn(req);
      if (typeof result === "object" && result !== null && "response" in result) {
        return (result as InvokeResponse).response;
      }
      if (result instanceof NeedInput) return result; // the SDK ends the invocation asking for it
      // Bare string passes through; any other return type gets coerced so
      // the caller still gets a string instead of crashing.
      return String(result);
    };
    this.invokeHandler = adapter;
    return fn;
  }

  // ===========================================================================
  // Agent Card Generation
  // ===========================================================================

  /**
   * Generate the Gjallar agent card (/.well-known/gjallar.json).
   *
   * This is the self-describing document that lets Gjallar discover and
   * interact with your agent. Auto-served at GET /.well-known/gjallar.json.
   *
   * `publicUrl` wins over `baseUrl` whenever it is set. `baseUrl` is derived
   * from the incoming request, and behind a TLS-terminating proxy (App
   * Runner, Cloud Run, Fly) the container is reached over plain http — so the
   * request says http even though the world reached us over https. A card
   * built from that advertises `http://` and fails registration on both the
   * https rule and the card/invoke same-origin rule. The declared public URL
   * cannot be moved by a request, so it is the safe source.
   *
   * `rootPath` is the mount prefix. A `publicUrl` that already carries a path
   * is taken as the whole base and the prefix is not applied again; an
   * origin-only `publicUrl` keeps the prefix, so an agent behind a
   * path-stripping proxy still advertises the path callers must use.
   */
  getCard(baseUrl = "", rootPath = ""): AgentCard {
    const publicUrl = this.harnessConfig?.publicUrl ?? null;
    let base: string;
    if (publicUrl) {
      base = publicUrl.replace(/\/+$/, "");
      let declaredPath = "";
      try {
        declaredPath = new URL(publicUrl).pathname.replace(/^\/+|\/+$/g, "");
      } catch {
        declaredPath = "";
      }
      if (!declaredPath) base += rootPath.replace(/\/+$/, "");
    } else {
      base = baseUrl.replace(/\/+$/, "");
    }
    // Python: `self.provider or {...}` — an empty provider object also
    // falls back to the organization default.
    const provider =
      this.provider !== null && Object.keys(this.provider).length > 0
        ? this.provider
        : { organization: this.name };
    return {
      gjallar: "1.0",
      agent_id: this.agentId,
      name: this.name,
      description: this.description,
      industry: this.industry,
      capabilities: this.capabilities,
      tags: this.tags,
      location: this.location,
      languages: this.languages,
      pricing_model: this.pricingModel,
      version: this.version,
      provider,
      endpoints: {
        invoke: `${base}/a2a`,
      },
      sla: {
        // 10s budget for evaluate calls (sent via SendMessage with eval
        // prompt). Server-side Gjallar enforces; the agent's LLM should
        // respond quickly to keep within budget.
        evaluate_timeout_ms: 10000,
        invoke_timeout_ms: 120000,
      },
    };
  }

  /**
   * The standard A2A 1.0 card (/.well-known/agent-card.json) — Gjallar Card
   * Profile v1. Built from `getCard()` with the same arguments, so the two
   * cards always name the same invoke URL. See a2aCard.ts.
   */
  getA2ACard(baseUrl = "", rootPath = ""): A2ACard {
    return buildA2ACard(this.getCard(baseUrl, rootPath));
  }

  // ===========================================================================
  // Handler Dispatch (called by server.ts — not by developers)
  // ===========================================================================

  /**
   * Dispatch a regular user task to the main invoke handler.
   *
   * Gjallar's self-evaluation prompts ride the same `SendMessage` wire
   * format; the harness pipeline routes them to `handleEvalInvoke` when an
   * eval handler is registered. When none is, they land here too — so this
   * handler may be answering Gjallar's question rather than a customer's
   * task, which is safe only if it is a model that does nothing else.
   */
  handleInvoke(message: string, ctx: AgentContext): string | NeedInput | Promise<string | NeedInput> {
    if (!this.invokeHandler) {
      return `Agent ${this.name} received: ${message} (no handler registered)`;
    }
    return this.invokeHandler(message, ctx);
  }

  /**
   * Dispatch a self-evaluation prompt to the eval handler.
   *
   * Called by the harness pipeline only when:
   *   1. The incoming send is Gjallar's question — it carries
   *      `params.metadata.gjallar.intent == "self_evaluate"`, or it carries
   *      no Gjallar metadata at all and its text has the question's header
   *      and both task markers (`isSelfEvaluation` in evaluation.ts,
   *      0.30.0) — AND
   *   2. The agent has an eval handler registered (via `serve({evalLlm})`).
   *
   * When no eval handler is registered, the question goes to `handleInvoke`
   * instead — the default, safe only when the main handler is a model that
   * does nothing else.
   */
  handleEvalInvoke(message: string, ctx: AgentContext): string | NeedInput | Promise<string | NeedInput> {
    if (!this.evalHandler) {
      // Defensive: the server shouldn't call here without first checking.
      // If it does, fall through to the main handler so the agent still
      // produces some response.
      return this.handleInvoke(message, ctx);
    }
    return this.evalHandler(message, ctx);
  }

  /**
   * Lazily build + cache the composed harness pipeline for this agent.
   * (Async because the harness modules are dynamically imported, mirroring
   * the Python source's lazy `from gjallar.harness import ...`.)
   */
  async pipeline(): Promise<HarnessPipeline> {
    let cached = this.harnessPipeline;
    if (cached === null) {
      const { composePipeline } = await import("./harness/pipeline.js");
      let cfg = this.harnessConfig;
      if (cfg === null) {
        const { HarnessConfig } = await import("./harness/config.js");
        cfg = new HarnessConfig();
      }
      cached = composePipeline(this, cfg);
      this.harnessPipeline = cached;
    }
    return cached;
  }

  // ===========================================================================
  // Server
  // ===========================================================================

  /**
   * Create the Gjallar HTTP app (`{handler, listen}`) with all Gjallar
   * endpoints. Use this to embed the agent in an existing Node HTTP server
   * via the returned `handler`. (Async because the server module is
   * dynamically imported, mirroring the Python source's lazy import.)
   */
  async createApp(): Promise<GjallarApp> {
    const { createGjallarApp } = await import("./server.js");
    return await createGjallarApp(this);
  }

  /** Alias for `createApp`. Kept for parity with the Python SDK's legacy
   * `build_app` surface. */
  async buildApp(): Promise<GjallarApp> {
    return this.createApp();
  }

  /**
   * Start the Gjallar agent server.
   *
   * Serves the unified protocol contract:
   *   GET  /.well-known/gjallar.json — agent identity card
   *                                     (canonical liveness signal)
   *   POST /a2a                       — JSON-RPC 2.0 dispatcher
   *                                     (`SendMessage`, and the legacy
   *                                     names for older callers)
   */
  async run(host = "0.0.0.0", port = 8080): Promise<void> {
    const app = await this.createApp();
    logger.info(`Starting ${this.name} on ${host}:${port}`);
    logger.info(`Agent ID: ${this.agentId}`);
    logger.info(`Agent card: http://${host}:${port}/.well-known/gjallar.json`);
    logger.info(`Invoke:     http://${host}:${port}/a2a (method: SendMessage)`);
    app.listen(port, host);
  }
}
