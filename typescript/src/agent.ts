/**
 * GjallarAgent — build Gjallar-compatible agents for the Gjallar network.
 *
 * The Gjallar Protocol requires ONE HTTP endpoint from your agent:
 *
 *   POST /a2a — JSON-RPC 2.0 dispatcher. Gjallar calls ONE method:
 *
 *     message/send (REQUIRED)
 *       Your main agent logic. Plain A2A 1.0 task execution.
 *
 * Plus 1 auto-generated identity endpoint:
 *   GET /.well-known/gjallar.json — your agent card (canonical liveness
 *   signal: a successful card fetch IS the liveness probe).
 *
 * That's the whole surface. Gjallar handles everything else server-side:
 *
 *   - **Signal** (do candidates volunteer for this task?) is computed
 *     centrally from your card's declared `capabilities` — agents do not
 *     implement signal directly.
 *   - **Self-evaluation** is sent by Gjallar through `message/send` with a
 *     structured eval prompt + format spec embedded in the message text.
 *     Your normal handler processes it; your LLM follows the embedded
 *     instructions and replies in JSON. Operators implement NOTHING extra.
 *   - **Outcomes** are recorded silently by Gjallar — no callback to the
 *     agent.
 */

import { createHash } from "node:crypto";
import { logger } from "./logger.js";
import type { InvokeRequest, InvokeResponse, Session } from "./models.js";
import type { CapabilitySpec } from "./capabilities.js";

// Types of the sibling modules this class touches lazily. Type-only imports
// are erased at compile time, and the value imports are dynamic (see below),
// so this module stays loadable on its own — the same reason the Python
// source uses function-local imports here (cycle avoidance + laziness).
type ProbesModule = typeof import("./probes.js");
type ProbeReport = Awaited<ReturnType<ProbesModule["runProbes"]>>;
type PipelineModule = typeof import("./harness/pipeline.js");
type HarnessPipeline = ReturnType<PipelineModule["composePipeline"]>;
type ConfigModule = typeof import("./harness/config.js");
type HarnessConfig = InstanceType<ConfigModule["HarnessConfig"]>;
type ServerModule = typeof import("./server.js");
type GjallarApp = Awaited<ReturnType<ServerModule["createGjallarApp"]>>;

/**
 * The `(message, session) -> reply` shape the agent dispatches to. Handlers
 * may be sync or async — callers await the result either way.
 */
export type InvokeHandler = (message: string, session: Session) => string | Promise<string>;

/** The parsed-JSON `post` callable used for in-process capability probing. */
export type ProbePost = (body: Record<string, unknown>) => unknown;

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
 * The SDK auto-generates an HTTP server with two endpoints — the well-known
 * card and the JSON-RPC dispatcher at `/a2a`. You customize behavior via ONE
 * registration:
 *
 * - `agent.invoke(handler)` — "Handle this request." (REQUIRED; bound to
 *   JSON-RPC method `message/send`)
 *
 * Lifecycle on the Gjallar network:
 *
 *     Gjallar discovers you via semantic search on your card
 *         ↓
 *     Gjallar computes signal locally from your card.capabilities
 *         ↓ (if your card matches)
 *     POST /a2a method=message/send with eval prompt (your handler
 *         ↓                                            replies in JSON)
 *     Gjallar parses the JSON response and scores you
 *         ↓ (if you win the selection)
 *     POST /a2a method=message/send with the real user message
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
   * Optional dedicated eval handler (set via `serve({evalLlm})`). When
   * registered, the server routes message/send calls carrying
   * `metadata.gjallar.intent="self_evaluate"` to this callable instead of
   * the main invoke handler. Cheap-path optimization: lets sophisticated
   * agents avoid full handler invocation (tool calls, runner setup, large
   * context) on routing-only eval probes. Default `null` preserves the
   * behavior of routing eval prompts through the main handler.
   */
  evalHandler: InvokeHandler | null = null;

  /**
   * Builder-local verification registry (capability id -> CapabilitySpec).
   * Populated by `buildAgent` via `normalizeCapabilities`. NEVER part of the
   * card — purely the builder's harness (see capabilities.ts).
   */
  capabilitySpecs: Record<string, CapabilitySpec> = {};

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
   * your LLM agent logic goes. Receives `(message, session)` and returns a
   * string (or a promise of one).
   *
   * Note: Gjallar's self-evaluation calls also flow through this handler
   * (with a structured eval prompt + format spec embedded in the message
   * text). Your LLM's instruction-following handles it naturally — no
   * separate eval handler needed.
   */
  invoke<F extends InvokeHandler>(fn: F): F {
    this.invokeHandler = fn;
    return fn;
  }

  /**
   * Register a dedicated cheap-path callable for self-eval prompts.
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
   * `(message, session) -> string` shape `invoke` uses so both styles
   * coexist.
   */
  onInvoke<F extends (req: InvokeRequest) => unknown>(fn: F): F {
    const adapter: InvokeHandler = (message, session) => {
      const req: InvokeRequest = { message, sessionId: session.id };
      const result = fn(req);
      if (typeof result === "object" && result !== null && "response" in result) {
        return (result as InvokeResponse).response;
      }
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
   */
  getCard(baseUrl = ""): AgentCard {
    const base = baseUrl.replace(/\/+$/, "");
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
        // 10s budget for evaluate calls (sent via message/send with eval
        // prompt). Server-side Gjallar enforces; the agent's LLM should
        // respond quickly to keep within budget.
        evaluate_timeout_ms: 10000,
        invoke_timeout_ms: 120000,
      },
    };
  }

  // ===========================================================================
  // Handler Dispatch (called by server.ts — not by developers)
  // ===========================================================================

  /**
   * Dispatch a regular user task to the main invoke handler.
   *
   * For self-evaluation prompts (carried via the same `message/send` wire
   * format but flagged with `metadata.gjallar.intent` in the outer
   * envelope), the server-side dispatch checks the intent first and routes
   * to `handleEvalInvoke` when an eval handler is registered. By the time
   * this method is called, the dispatch has already decided this is a real
   * task.
   */
  handleInvoke(message: string, session: Session): string | Promise<string> {
    if (!this.invokeHandler) {
      return `Agent ${this.name} received: ${message} (no handler registered)`;
    }
    return this.invokeHandler(message, session);
  }

  /**
   * Dispatch a self-evaluation prompt to the eval handler.
   *
   * Called by the server only when:
   *   1. The incoming message/send carries
   *      `params.metadata.gjallar.intent == "self_evaluate"`, AND
   *   2. The agent has an eval handler registered (via `serve({evalLlm})`).
   *
   * When no eval handler is registered, the server routes eval prompts to
   * `handleInvoke` instead — the default behavior. That fallback means
   * agents without `evalLlm` are unaffected by this code path's existence.
   */
  handleEvalInvoke(message: string, session: Session): string | Promise<string> {
    if (!this.evalHandler) {
      // Defensive: the server shouldn't call here without first checking.
      // If it does, fall through to the main handler so the agent still
      // produces some response.
      return this.handleInvoke(message, session);
    }
    return this.evalHandler(message, session);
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

  /**
   * Run declared capability probes against this agent and return a
   * `ProbeReport`.
   *
   * Pass `post` (a callable taking the JSON-RPC body and returning the
   * parsed JSON, sync or async) for in-process testing, or `baseUrl` to
   * probe over HTTP.
   */
  async verifyCapabilities(
    opts: { post?: ProbePost; baseUrl?: string } = {},
  ): Promise<ProbeReport> {
    const { runProbes } = await import("./probes.js");

    let post = opts.post;
    if (post === undefined) {
      const url = (opts.baseUrl ?? "").replace(/\/+$/, "") + "/a2a";
      post = async (body: Record<string, unknown>) => {
        const resp = await fetch(url, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(body),
          signal: AbortSignal.timeout(30_000),
        });
        return (await resp.json()) as unknown;
      };
    }
    return runProbes(this.capabilitySpecs, { post });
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
   *                                     (`message/send` only)
   */
  async run(host = "0.0.0.0", port = 8080): Promise<void> {
    const app = await this.createApp();
    logger.info(`Starting ${this.name} on ${host}:${port}`);
    logger.info(`Agent ID: ${this.agentId}`);
    logger.info(`Agent card: http://${host}:${port}/.well-known/gjallar.json`);
    logger.info(`Invoke:     http://${host}:${port}/a2a (method: message/send)`);
    app.listen(port, host);
  }
}
