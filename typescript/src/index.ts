/**
 * gjallar-sdk — publish an agent on the Gjallar network.
 *
 * The 90% path is a single call:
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
 * `serve()` runs a Gjallar-compliant HTTP server with the unified contract:
 * `GET /.well-known/gjallar.json` for the card (canonical liveness signal)
 * and `POST /a2a` for JSON-RPC dispatch. `message/send` is the single method
 * — Gjallar routes self-evaluation prompts through the same handler via
 * `metadata.gjallar.intent="self_evaluate"`.
 *
 * If you want more control — embedding the agent in a bigger Node server, or
 * driving the runtime yourself — reach for `GjallarAgent`, which is the class
 * `serve()` builds internally.
 *
 * (Port of the Python `gjallar` package's public surface. The Python-private
 * probe runner and CLI command modules are reached through
 * `agent.verifyCapabilities()` and the `gjallar` bin, not re-exported here —
 * same as Python's `__init__.py`.)
 */

export const VERSION = "0.18.0";

// Simple API — start here
export { serve, buildAgent, defineAgent, resolvePort } from "./simple.js";
export type {
  Handler,
  BuildAgentOptions,
  DefineAgentOptions,
  ServeOptions,
} from "./simple.js";

// Power-user API
export { GjallarAgent, stableAgentId } from "./agent.js";
export type {
  AgentCard,
  GjallarAgentOptions,
  InvokeHandler,
  ProbePost,
} from "./agent.js";

// Protocol models (used by class-based GjallarAgent agents).
// Capability = wire model (id/name/description/tags); CapabilitySpec = the
// rich, builder-local primitive that carries behavior + probe (never on the
// card).
export type { Capability, InvokeRequest, InvokeResponse, AgentContext } from "./models.js";

// Verifiable capabilities
export {
  Action,
  Assertion,
  CapabilitySpec,
  CapabilityState,
  Probe,
  normalizeCapabilities,
} from "./capabilities.js";
export type {
  AssertionCheckResult,
  CapabilityInput,
  CardCapability,
  JsonSchema,
} from "./capabilities.js";

// Security/reliability harness — secure defaults + escape hatches
export { HarnessConfig, parseRate } from "./harness/config.js";
export type {
  GuardContext,
  HarnessConfigInit,
  InputValidator,
  OutputFilter,
  AgentContextLike,
  SignatureMode,
} from "./harness/config.js";
export { HarnessReject } from "./harness/errors.js";
export type { HarnessRejectInit } from "./harness/errors.js";
export { InputGuard, OutputGuard, RateLimitGuard, SizeLimitGuard } from "./harness/guards.js";
export { NonceCache, SignatureGate } from "./harness/signature.js";
export type {
  IssuerKeyResolver,
  NonceCacheOptions,
  SignatureGateDeps,
} from "./harness/signature.js";
export { composePipeline } from "./harness/pipeline.js";
export type {
  HarnessPipeline,
  PipelineAgent,
  PipelineCallArgs,
  PipelineDeps,
  PipelineRunArgs,
} from "./harness/pipeline.js";

// Signing / invocation-proof verification
export {
  didWebFromUrl,
  didWebToUrl,
  extractEd25519KeyFromDid,
  hashContent,
  jcsCanonical,
  resolveIssuerKey,
  verifyInvocationProof,
} from "./signing.js";
export type {
  DidFetch,
  NonceStoreLike,
  SignatureVerificationResult,
  VerifyInvocationProofOptions,
} from "./signing.js";

// HTTP wire layer
export { createGjallarApp, extractCallback, setGjallarLogLevel } from "./server.js";
export type { GjallarApp, GjallarLogLevel } from "./server.js";

// Conversation-history pull — history.fetch() / history.recall()
export * as history from "./history.js";
export {
  PROVIDER_FORMATS,
  model,
  recallTool,
  recallToolFunction,
  resolveFormat,
} from "./toolFormats.js";
export type { ModelName } from "./toolFormats.js";
