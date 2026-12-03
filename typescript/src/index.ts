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
 * `GET /.well-known/gjallar.json` for the card (canonical liveness signal),
 * the same agent as a standard A2A 1.0 card at
 * `GET /.well-known/agent-card.json`, and `POST /a2a` for JSON-RPC dispatch. `SendMessage` is the single method
 * — Gjallar's self-evaluation prompts arrive on it too, flagged
 * `metadata.gjallar.intent="self_evaluate"`. They go to `evalLlm` when you
 * pass one, else to your handler: fine for a model-only handler, not for one
 * that runs tools or paid APIs — pass
 * `evalLlm: evalLlmFrom(ask, capabilities)` for those.
 *
 * If you want more control — embedding the agent in a bigger Node server, or
 * driving the runtime yourself — reach for `GjallarAgent`, which is the class
 * `serve()` builds internally.
 *
 * (Port of the Python `gjallar` package's public surface. The CLI command
 * modules are reached through the `gjallar` bin, not re-exported here — same
 * as Python's `__init__.py`.)
 */

export const VERSION = "0.36.0";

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
} from "./agent.js";

// Protocol models (used by class-based GjallarAgent agents).
// Capability = wire model (id/name/description/tags); CapabilitySpec is the
// same declaration as a class, and Action adds `scopes`.
export type { Capability, InvokeRequest, InvokeResponse, AgentContext, Answer } from "./models.js";
export { answerFor, answerValuesFor } from "./models.js";
// What an agent needs before it can go on (0.29.0) — needs.ts
export {
  needInput,
  needInputTool,
  needInputFromToolCall,
  parseMarked,
  NeedInput,
  NeedInputValidationError,
  Need,
  NEED_INPUT_TOOL_NAME,
  NEED_INPUT_TOOL_DESCRIPTION,
  NEED_INPUT_PARAMETERS_SCHEMA,
} from "./needs.js";
export { needInputToolSpec } from "./toolFormats.js";
export type { NeedInit, NeedKind } from "./needs.js";
export { GJALLAR_NOTICE } from "./notice.js";
// Guarded tools and consent receipts (action consent) — guard.ts,
// consent.ts. The Python package's root exports `guarded` and
// `idempotency_key`.
export {
  guardedTool,
  idempotencyKey,
  GUARD_EFFECTS,
  RECORDED,
  NOT_IN_REQUEST,
  EVALUATION,
  QUESTION_PENDING,
  UNVERIFIED,
  BAD_ARGUMENTS,
  DECLINED,
  ALREADY_DONE,
  CONSENT_UNAVAILABLE,
} from "./guard.js";
export type { GuardEffect, GuardedTool, GuardedToolSpec } from "./guard.js";
export {
  validateProposal,
  proposalCanonical,
  proposalAct,
  consentField,
  verifyReceipt,
  redeemReceipt,
  ProposalError,
  CONSENT_OPTIONS,
  CONSENT_RECEIPT_TYPE,
  PROPOSAL_ACTIONS,
  REDEEM_STATUSES,
} from "./consent.js";
export type {
  Proposal,
  ProposalAction,
  ProposalScalar,
  ProposalValue,
  ReceiptRejection,
  ReceiptVerification,
  RedeemOptions,
  RedeemStatus,
  VerifiedReceipt,
  VerifyReceiptOptions,
} from "./consent.js";
// Gjallar's "can you do this?" question, answered by a model and checked in
// code (0.30.0) — evaluation.ts. The Python package's root exports the same
// names (src/gjallar/__init__.py), snake_cased.
export {
  evalLlmFrom,
  verdictFromReply,
  declineVerdict,
  isSelfEvaluation,
  evaluationTask,
  InvalidVerdict,
  EVALUATION_UNAVAILABLE,
  DEFAULT_EVALUATION_PROMPT,
} from "./evaluation.js";
export type { Ask, EvalLlmFromOptions } from "./evaluation.js";

// The standard A2A 1.0 card served beside gjallar.json — Gjallar Card
// Profile v1 — and the check `gjallar verify` runs on a fetched one.
export { A2A_CARD_PATH, CARD_EXTENSION_URI, a2aCardProblems, buildA2ACard } from "./a2aCard.js";
export type {
  A2ACard,
  A2AExtension,
  A2AInterface,
  A2AProvider,
  A2ASkill,
  GjallarCardParams,
} from "./a2aCard.js";

// Capability declarations. `Probe`/`Assertion`/`CapabilityState` were removed
// in 0.20.0 — see capabilities.ts.
export { Action, CapabilitySpec, normalizeCapabilities } from "./capabilities.js";
export type { CapabilityInput, CardCapability } from "./capabilities.js";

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
// Only the SDK's guards answer with HarnessReject's status and code; the
// agent's own refusals and blank replies leave as -32000 (AgentRefusal,
// EmptyReply). A 429 is a RateLimited naming the bucket it charged.
export {
  AGENT_REFUSAL_RPC_CODE,
  AgentRefusal,
  EMPTY_REPLY_CLASS,
  EmptyReply,
  HarnessReject,
} from "./harness/errors.js";
export type { AgentRefusalInit, HarnessRejectInit } from "./harness/errors.js";
export {
  GJALLAR_EVAL_BUCKET,
  GJALLAR_TASK_BUCKET,
  IP_BUCKET,
  InputGuard,
  OutputGuard,
  RateLimitGuard,
  RateLimited,
  SizeLimitGuard,
} from "./harness/guards.js";
// The limits below what Gjallar may send, which createGjallarApp warns about.
export {
  NETWORK_FLOOR_BODY_BYTES,
  NETWORK_FLOOR_MESSAGE_BYTES,
  NETWORK_FLOOR_RATE_PER_MIN,
  networkFloorProblems,
} from "./harness/floors.js";
export { NonceCache, SignatureGate } from "./harness/signature.js";
export type {
  IssuerKeyResolver,
  NonceCacheOptions,
  SignatureGateDeps,
} from "./harness/signature.js";
export { composePipeline } from "./harness/pipeline.js";
export type {
  HarnessPipeline,
  PipelineAdmitArgs,
  PipelineAgent,
  PipelineCallArgs,
  PipelineDeps,
  PipelineRunArgs,
} from "./harness/pipeline.js";
// When recent task failures make the agent decline Gjallar's question (0.31.0)
export { RecentTasksFailed, TaskHealth } from "./harness/taskHealth.js";
export type { TaskHealthInit } from "./harness/taskHealth.js";

// Signing / invocation-proof verification
export {
  ISSUER_REFRESH_MIN_INTERVAL_S,
  MAX_ISSUER_KEYS,
  REFRESH_REASONS,
  didWebFromUrl,
  didWebToUrl,
  extractEd25519KeyFromDid,
  extractEd25519KeysFromDid,
  hashContent,
  jcsCanonical,
  primeIssuerKeys,
  refreshIssuerKeys,
  resolveIssuerKey,
  resolveIssuerKeys,
  verifyInvocationProof,
} from "./signing.js";
export type {
  DidFetch,
  IssuerKeyOptions,
  NonceStoreLike,
  SignatureVerificationResult,
  VerifyInvocationProofOptions,
} from "./signing.js";

// HTTP wire layer
export { createGjallarApp, extractCallback, setGjallarLogLevel } from "./server.js";
export type { GjallarApp, GjallarLogLevel } from "./server.js";

// Conversation-history pull — history.fetch() / history.recall()
export * as history from "./history.js";
// The same read as a model tool: fetchTool() is the schema, runFetchTool() runs it.
export {
  FETCH_TOOL_NAME,
  HistoryToolLimits,
  fetchToolFunction,
  runFetchTool,
} from "./historyTool.js";
export type { FetchToolResult } from "./historyTool.js";
export {
  PROVIDER_FORMATS,
  fetchTool,
  model,
  recallTool,
  recallToolFunction,
  resolveFormat,
} from "./toolFormats.js";
export type { ModelName } from "./toolFormats.js";
