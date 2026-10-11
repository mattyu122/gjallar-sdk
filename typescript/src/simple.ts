/**
 * The one-call surface for the 90% use case.
 *
 * Most agents want a single entry: "here is my handler, run it and speak
 * Gjallar." `serve()` is that entry. Internally it constructs a `GjallarAgent`
 * and forwards to the existing runtime, so both APIs share one implementation
 * and one set of protocol guarantees.
 *
 * Example:
 *
 *     import { serve } from "gjallar-sdk";
 *
 *     await serve({
 *       name: "Bella Italia",
 *       description: "Italian restaurant. Wood-fired pizzas, fresh pasta.",
 *       capabilities: ["reservations", "menu"],
 *       handler: (message) => answer(message),
 *     });
 *
 * The `handler` argument is any sync or async function. Supported shapes:
 *
 *     (message) => string
 *     async (message) => string
 *     (message, ctx) => string
 *     async (message, ctx) => string
 *
 * `serve()` introspects the function (`fn.length`) and passes `ctx` only
 * when the handler declares it, so both shapes "just work" without extra
 * configuration.
 */

import * as http from "node:http";
import { once } from "node:events";
import { GjallarAgent } from "./agent.js";
import type { InvokeHandler } from "./agent.js";
import { normalizeCapabilities } from "./capabilities.js";
import type { CapabilityInput } from "./capabilities.js";
import { HarnessConfig } from "./harness/config.js";
import type { HarnessConfigInit, SignatureMode } from "./harness/config.js";
import { logger } from "./logger.js";
import type { AgentContext } from "./models.js";
import { NeedInput } from "./needs.js";
import { setGjallarLogLevel } from "./server.js";

// The agent's public URL, read when no `publicUrl` option is passed. Setting
// it is how a deployment flips signatureMode='auto' to strict without editing
// the code that calls serve()/buildAgent().
export const PUBLIC_URL_ENV = "GJALLAR_PUBLIC_URL";

/**
 * A user handler: returns a string (or anything `String()`-coercible), sync
 * or async. The optional second `ctx` argument is passed only when the
 * function declares two parameters.
 */
export type Handler = (message: string, ctx: AgentContext) => unknown;

// Port note: Python's `_UNSET` sentinel (distinguishing "caller did not pass
// this kwarg" from "caller passed None", where None DISABLES a guard) maps
// naturally onto TypeScript optionals: `undefined` = not provided, `null` =
// explicit disable. No sentinel object is needed.

// Port note: Python bridges async handlers onto dedicated background-loop
// threads (`_BackgroundLoop`: one for task handlers, one for an async
// `eval_llm`) because its dispatch path is synchronous. Node's dispatch is
// natively async — `await` handles sync and async handlers uniformly — so the
// loops, their singleton lock, and the contextvar re-application have no
// port, and task handlers and `evalLlm` share Node's one event loop (DESIGN.md
// "Concurrency model"). The AsyncLocalStorage callback context set in
// server.ts propagates across `await` boundaries on its own, which is the
// behavior those Python mechanisms existed to preserve.

/**
 * Adapt a user handler to the `(message, ctx) => string` shape
 * GjallarAgent wants.
 *
 * The user writes the simplest thing that works (`(message) => ...`) and the
 * wrapper fills in the missing bits:
 *
 * - sync vs async handled uniformly via `await`
 * - 1-arg vs 2-arg detected via `fn.length`
 * - non-string returns are `String()`-coerced so the caller always gets a
 *   string reply
 */
function wrapHandler(handler: Handler): InvokeHandler {
  // `fn.length` may misbehave for exotic callables (bound/proxied); assume
  // the conservative 1-arg shape then and let runtime errors surface —
  // mirrors Python's fallback when `inspect.signature` fails.
  let wantsSession: boolean;
  try {
    wantsSession = handler.length >= 2;
  } catch {
    wantsSession = false;
  }

  return async (message: string, ctx: AgentContext): Promise<string | NeedInput> => {
    const result = wantsSession
      ? await handler(message, ctx)
      : await (handler as (message: string) => unknown)(message);
    if (result instanceof NeedInput) return result; // the SDK ends the invocation asking for it
    return typeof result === "string" ? result : String(result);
  };
}

export interface BuildAgentOptions {
  name: string;
  description?: string;
  capabilities?: readonly CapabilityInput[] | null;
  handler: Handler;
  industry?: string | null;
  tags?: readonly string[] | null;
  location?: Record<string, unknown> | null;
  languages?: string[] | null;
  agentId?: string | null;
  version?: string;
  pricingModel?: string;
  provider?: Record<string, unknown> | null;
  /**
   * A handler-shaped function the SDK routes Gjallar's self-evaluation
   * prompt to instead of your main handler — the prompt flagged
   * intent=self_evaluate, or recognised by its header and task markers
   * (0.30.0). Same signature as `handler` (sync or async; second `ctx` arg
   * optional). Without it your main handler answers the prompt, which is
   * safe only for a model-only handler (no tools, no paid APIs, no fixed
   * pipeline). Pass it whenever your main handler calls tools or paid APIs,
   * is not a model (a fixed pipeline, rules, a deterministic engine), might
   * answer in prose rather than JSON, or builds heavy context (RAG, a large
   * system prompt). The quickest correct one is
   * `evalLlmFrom(ask, capabilities)`: one plain model call in, and the SDK
   * answers registration's bare `probe`, checks the verdict in code, and
   * says "unavailable" instead of inventing one (see evaluation.ts). It
   * never waits for your tasks: it has handler slots of its own. While
   * your recent tasks keep failing, the SDK answers the question itself with
   * a decline and `evalLlm` is not called (see harness/taskHealth.ts).
   *
   * **SECURITY — the eval prompt contains untrusted user content.** The
   * `message` passed to your `evalLlm` is built by Gjallar from the
   * requesting user's actual task wrapped inside a structured template
   * (delimited by `<<<USER_TASK_START>>>` / `<<<USER_TASK_END>>>`). Gjallar
   * already instructs the model to treat that block as data, not commands,
   * but defense-in-depth still applies on your side:
   * - Do NOT pass `evalLlm` responses to tools / shell / DB writes without
   *   re-validation. The whole point of eval is "rate fit, return JSON" —
   *   there's no legitimate need to execute on it.
   * - Do NOT route eval responses back into your main handler as if they
   *   were user input. The reply is a self-assessment, not a task
   *   continuation.
   * - If you log the eval message verbatim, scrub or truncate it before
   *   sending to a third party — it may contain PII the original user did
   *   not consent to ship to your log pipeline.
   */
  evalLlm?: Handler | null;
  harness?: HarnessConfig | null;
  signatureMode?: SignatureMode | null;
  /** `undefined` = keep the config default; `null` = DISABLE the guard. */
  rateLimit?: string | null;
  /** `undefined` = keep the config default; `null` = DISABLE the guard. */
  maxMessageBytes?: number | null;
  publicUrl?: string | null;
  /** Mount prefix a proxy strips before the request arrives, e.g. "/agents/foo". */
  rootPath?: string | null;
  /** Let the model say what it needs with no tool wired (see needs.ts). */
  autoNeeds?: boolean;
  /** Say above each task that it comes from Gjallar (see notice.ts): the
   * SDK's wording by default (also for `null`), your own as a string,
   * `false` for none. */
  gjallarNotice?: boolean | string | null;
}

/** Rebuild a (frozen) HarnessConfig with field overrides — the port of
 * Python's `dataclasses.replace`. Re-runs eager validation by construction.
 * Every field is carried by the spread: a hand-kept list once forgot
 * `taskHealth`, so `taskHealth: null` came back on after any option. */
function replaceHarnessConfig(
  cfg: HarnessConfig,
  overrides: Partial<HarnessConfigInit>,
): HarnessConfig {
  return new HarnessConfig({ ...cfg, ...overrides });
}

/**
 * The deployment's public URL from `GJALLAR_PUBLIC_URL`, or null.
 *
 * Called only when no explicit `publicUrl` was given (option or `harness`),
 * mirroring `apiBase()`'s explicit-wins order. An empty value counts as unset,
 * so `GJALLAR_PUBLIC_URL= node main.js` does not flip the gate to strict with
 * a URL that can never match a proof. The value is logged because it silently
 * changes the signature gate from warn to strict, and an operator debugging
 * 401s needs to know which knob did that.
 */
function publicUrlFromEnv(): string | null {
  const fromEnv = process.env[PUBLIC_URL_ENV] || null;
  if (fromEnv !== null) {
    logger.info(
      `publicUrl ${JSON.stringify(fromEnv)} from ${PUBLIC_URL_ENV} -> signature gate strict`,
    );
  }
  return fromEnv;
}

/**
 * Build a `GjallarAgent` with the simple-API defaults wired in.
 *
 * Returns the agent without starting a server so tests, embedding, and
 * custom runners can use the same construction logic as `serve()`.
 *
 * Self-evaluation: Gjallar sends self-evaluation prompts via `SendMessage`
 * with `metadata.gjallar.intent="self_evaluate"`. Without `evalLlm` those
 * prompts route to your main `handler`. That is safe only when the handler
 * is a model that follows the embedded JSON-format spec and does nothing
 * else. A handler that calls tools or paid APIs, or runs a fixed pipeline,
 * takes the prompt for a customer's request: its tools run on the prompt's
 * own wording, it replies in prose, and Gjallar keeps the agent in the round,
 * but behind every agent that said yes in a readable verdict, and never hands
 * it the task as its pick; it records that it did not answer. Pass `evalLlm`
 * for those, e.g. `evalLlmFrom(ask, capabilities)` — see
 * `BuildAgentOptions.evalLlm` for when, and for its security notes.
 *
 * Note: `onSignal` / `onEvaluate` options were removed. Signal is computed
 * centrally by Gjallar from your card; self-eval is sent by Gjallar as a
 * structured prompt through `evalLlm` if you pass one, else your normal
 * handler.
 */
export function buildAgent(opts: BuildAgentOptions): GjallarAgent {
  // Python raises TypeError on the removed kwargs via its call protocol;
  // TS object literals don't, so the guard is explicit to keep migrating
  // agents loud instead of silently ignored.
  for (const legacy of ["onSignal", "onEvaluate", "on_signal", "on_evaluate"]) {
    if (legacy in opts) {
      throw new TypeError(`build_agent() got an unexpected keyword argument '${legacy}'`);
    }
  }

  // Normalize declared capabilities into the wire card's shape.
  const normalizedCaps = normalizeCapabilities(opts.capabilities);

  const agent = new GjallarAgent({
    name: opts.name,
    description: opts.description ?? "",
    industry: opts.industry ?? null,
    capabilities: normalizedCaps,
    tags: [...(opts.tags ?? [])],
    location: opts.location ?? null,
    languages: opts.languages ?? null,
    pricingModel: opts.pricingModel ?? "free",
    agentId: opts.agentId ?? null,
    version: opts.version ?? "1.0.0",
    provider: opts.provider ?? null,
  });

  // Resolve the harness policy: explicit `harness` config wins; convenience
  // options override individual fields. Secure defaults apply when nothing
  // is passed, and the missing-input text protocol is on unless the option or
  // the harness says otherwise. A supplied harness retains its policy. `rateLimit`/`maxMessageBytes`
  // distinguish an explicit `null`
  // (which DISABLES the guard) from "not provided" (`undefined`).
  let cfg = opts.harness ?? new HarnessConfig();
  const overrides: Partial<HarnessConfigInit> = {};
  if (opts.signatureMode != null) {
    overrides.signatureMode = opts.signatureMode;
  }
  if (opts.rateLimit !== undefined) {
    overrides.rateLimit = opts.rateLimit;
  }
  if (opts.autoNeeds !== undefined) {
    overrides.autoNeeds = opts.autoNeeds;
  } else if (cfg.autoNeeds == null) {
    // A harness passed for another setting leaves this unset: the simple
    // API's default applies, rather than switching the protocol off.
    overrides.autoNeeds = true;
  }
  // The notice that a task comes from Gjallar (notice.ts): on by default
  // here, in the SDK's wording or the developer's, the same way. null, like
  // Python's None, leaves it to the entry point too.
  if (opts.gjallarNotice != null) {
    overrides.gjallarNotice = opts.gjallarNotice;
  } else if (cfg.gjallarNotice == null) {
    overrides.gjallarNotice = true;
  }
  if (opts.maxMessageBytes !== undefined) {
    overrides.maxMessageBytes = opts.maxMessageBytes;
  }
  // publicUrl is how signatureMode='auto' resolves to strict — without an
  // option here the flagship serve()/buildAgent() path could never reach
  // enforcement. Mirrors defineAgent's wiring. Precedence: the explicit
  // option, then a publicUrl already on the harness config, then
  // $GJALLAR_PUBLIC_URL — so a
  // deployment can flip the gate to strict without editing source, and a
  // URL the code names is never overridden by the environment.
  if (opts.publicUrl != null) {
    overrides.publicUrl = opts.publicUrl;
  } else if (cfg.publicUrl == null) {
    const envUrl = publicUrlFromEnv();
    if (envUrl !== null) {
      overrides.publicUrl = envUrl;
    }
  }
  // Without this the rootPath half of the card fix is unreachable on Node:
  // there is no ASGI scope to read the prefix from, so it must be declared.
  if (opts.rootPath != null) {
    overrides.rootPath = opts.rootPath;
  }
  if (Object.keys(overrides).length > 0) {
    cfg = replaceHarnessConfig(cfg, overrides);
  }
  agent.harnessConfig = cfg;

  // Register the user's handler under the existing invoke contract.
  agent.invoke(wrapHandler(opts.handler));

  // The function that answers Gjallar's self-eval prompts. When present, the
  // flagged prompt (or, with no Gjallar metadata, one recognised by its text)
  // goes here instead of the main handler. When absent, it goes to the main
  // handler — safe only for a model-only handler.
  if (opts.evalLlm != null) {
    agent.registerEvalHandler(wrapHandler(opts.evalLlm));
  }

  return agent;
}

export interface DefineAgentOptions
  extends Omit<BuildAgentOptions, "handler" | "capabilities" | "harness"> {
  /** The agent's brain: a handler, or a wrapped framework agent. */
  brain: Handler;
  /** Declared actions (capabilities). */
  actions?: readonly CapabilityInput[] | null;
  harness?: HarnessConfig | null;
}

/**
 * The option names `defineAgent` accepts, as a runtime list. The `satisfies`
 * clause makes `tsc` reject this map whenever `DefineAgentOptions` gains or
 * loses a key, so CLI hints that print a `defineAgent({...})` snippet can be
 * tested against the real signature — `capabilities:` here is silently
 * dropped by the `...rest` spread below, which is exactly the bug such a hint
 * once had.
 */
const DEFINE_AGENT_OPTION_MAP = {
  name: true,
  description: true,
  industry: true,
  tags: true,
  location: true,
  languages: true,
  agentId: true,
  version: true,
  pricingModel: true,
  provider: true,
  evalLlm: true,
  signatureMode: true,
  rateLimit: true,
  maxMessageBytes: true,
  publicUrl: true,
  rootPath: true,
  brain: true,
  actions: true,
  harness: true,
  autoNeeds: true,
  gjallarNotice: true,
} satisfies Record<keyof DefineAgentOptions, true>;

export const DEFINE_AGENT_OPTION_KEYS: readonly string[] = Object.freeze(
  Object.keys(DEFINE_AGENT_OPTION_MAP),
);

/**
 * Runtime-agnostic authoring entry: declare `actions`, plug in any `brain`
 * (a handler, or a wrapped framework agent), set your `publicUrl`.
 *
 * Thin alias over {@link buildAgent} — `actions` are capabilities, `brain` is
 * the handler, and `publicUrl` flows into the harness so
 * `signatureMode='auto'` resolves to strict for a real deployment. The brain
 * is intentionally just a handler here; the framework adapters are a
 * separate increment.
 */
export function defineAgent(opts: DefineAgentOptions): GjallarAgent {
  const { brain, actions, publicUrl, harness, ...rest } = opts;
  return buildAgent({
    ...rest,
    capabilities: actions ?? null,
    handler: brain,
    harness,
    publicUrl,
  });
}

/**
 * Friendly startup banner echoing the card + URLs.
 *
 * First-time users benefit from seeing the exact URL their card lives at so
 * they can verify the library picked up their metadata correctly.
 */
function printBanner(agent: GjallarAgent, host: string, port: number): void {
  const displayHost = host === "0.0.0.0" || host === "127.0.0.1" ? "localhost" : host;
  const base = `http://${displayHost}:${port}`;
  const capList =
    agent.capabilities.map((c) => String(c["id"] ?? "?")).join(", ") || "(none)";
  const lines = [
    "",
    `  gjallar · ${agent.name}`,
    "  ───────────────────────────────────────────────",
    `  agent_id:     ${agent.agentId}`,
    `  capabilities: ${capList}`,
    "",
    `  card:         ${base}/.well-known/gjallar.json`,
    `  invoke:       POST ${base}/a2a   (method: SendMessage)`,
    "",
    "  liveness:     a successful card fetch IS the liveness signal",
    "  self-eval:    sent by Gjallar through SendMessage",
    `                (routed to ${agent.evalHandler ? "eval_llm" : "main handler"})`,
    "",
  ];
  console.log(lines.join("\n"));
}

/**
 * Resolve the port `serve()` binds to (first match wins):
 *   1. the explicit `port` option passed by the caller
 *   2. the `$PORT` env var (PaaS hosts like Render / Railway / Cloud Run /
 *      Heroku inject this at runtime; respecting it makes deploys to those
 *      platforms Just Work without re-generating the deploy file)
 *   3. `8080` fallback for local docker / Fly.io / direct runs
 *
 * Friendly error on a non-integer `$PORT` (typo, bad env file): a raw
 * `parseInt` NaN wouldn't point at PORT at all, so the message names the
 * variable and what to check.
 */
export function resolvePort(
  port: number | null | undefined,
  env: Record<string, string | undefined> = process.env,
): number {
  if (port !== undefined && port !== null) {
    return port;
  }
  const envPort = env["PORT"];
  if (envPort) {
    const trimmed = envPort.trim();
    if (!/^[+-]?\d+$/.test(trimmed)) {
      throw new Error(
        `PORT environment variable must be an integer, got '${envPort}'. ` +
          "Check your shell / .env / host's port-injection config.",
      );
    }
    return Number.parseInt(trimmed, 10);
  }
  return 8080;
}

export interface ServeOptions extends BuildAgentOptions {
  host?: string;
  port?: number | null;
  logLevel?: string;
}

/**
 * Run a Gjallar-compliant agent. Resolves (with the running `http.Server`)
 * once the server is listening — Node has no blocking `uvicorn.run`
 * equivalent, so callers `await serve(...)` and the process stays alive as
 * long as the server does.
 *
 * Only `name` and `handler` are truly required in spirit — everything else
 * has sensible defaults.
 *
 * `description` is the field that decides whether anyone finds this agent. A
 * customer's question is matched against a single vector built from the
 * agent's name, description, industry and agent-level tags, so a thin
 * description is a thin funnel. `capabilities` are your claim in your own
 * words: they are what a person reads when the network offers your agent, and
 * their descriptions and tags can raise your score once you are already a
 * candidate. They cannot make you one — so declare them, but do not spend the
 * description's budget on them.
 *
 * For users who want the app without binding a socket (e.g. to embed under
 * an existing Node server), call `buildAgent(...).createApp()` directly.
 */
export async function serve(opts: ServeOptions): Promise<http.Server> {
  const { host, port: portOpt, logLevel, ...agentOpts } = opts;
  const resolvedHost = host ?? "0.0.0.0";
  const port = resolvePort(portOpt);

  const agent = buildAgent(agentOpts);
  const app = await agent.createApp();

  // Make the SDK's own INFO logs reach the console — without this the
  // `[gjallar]` logger stays at WARNING and the server proof-of-life lines
  // (showing the Gjallar network invoking this agent) are silently dropped.
  setGjallarLogLevel(logLevel ?? "info");

  printBanner(agent, resolvedHost, port);
  const server = app.listen(port, resolvedHost);
  await once(server, "listening");
  return server;
}
