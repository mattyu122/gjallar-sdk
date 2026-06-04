// ============================================================================
// Gjall Protocol Types — TypeScript equivalents of apps/api/app/models/gjall.py
// ============================================================================

/**
 * A single capability an agent advertises.
 */
export interface Capability {
  /** Capability identifier (e.g. "reservations") */
  id: string;
  /** Human-readable name */
  name: string;
  /** What this capability does */
  description?: string;
  /** Searchable tags */
  tags?: string[];
}

/**
 * Configuration for creating a Gjall agent.
 */
export interface AgentConfig {
  /** Unique agent identifier (UUID) */
  agentId: string;
  /** Human-readable agent name */
  name: string;
  /** What this agent does */
  description: string;
  /** Industry category (e.g. "restaurant", "salon", "law_firm") */
  industry?: string;
  /** Capabilities this agent offers */
  capabilities?: Capability[];
  /** Searchable tags */
  tags?: string[];
  /** Semantic version string */
  version?: string;
  /** Location context (e.g. { city: "Manhattan", region: "NY" }) */
  location?: Record<string, unknown>;
}

// ============================================================================
// Self-evaluate — confidence rating, called by Gjall's broadcast funnel
// ============================================================================

/**
 * Self-evaluation request sent to candidate agents during broadcast.
 * Delivered via `message/send` with `metadata.gjall.intent="self_evaluate"`
 * (the standalone `agenthub/self_evaluate` method was removed in 0.8.0).
 *
 * `contextId` is the A2A-standard conversation grouping key — stable across
 * all turns of the same conversation. Optional; absent for one-shot evaluations.
 */
export interface EvaluateRequest {
  /** A2A-standard conversation grouping key. Stable across turns. */
  contextId?: string;
  task_id: string;
  /** The user's actual task/query */
  message: string;
  /** User preference memories for personalization */
  user_preferences: string[];
  /** Additional context (conversation history summary, etc.) */
  context?: Record<string, unknown>;
  /** Confidence from the signal phase (for reference) */
  signal_confidence: number;
  /** Broadcast category (agent's industry) */
  category: string;
}

/**
 * Agent's LLM-powered self-evaluation of task fitness.
 */
export interface EvaluateResponse {
  agent_id: string;
  /** How confident the agent is it can handle this task (0.0-1.0) */
  confidence: number;
  /** One-sentence explanation of confidence level */
  reasoning: string;
  /** Specific capabilities relevant to this task */
  capabilities_matched: string[];
  /** Estimated number of tool calls / turns needed */
  estimated_steps: number;
  /** Final yes/no -- agent may decline after seeing full task */
  can_handle: boolean;
}

// ============================================================================
// Invoke — task execution, called on the broadcast winner via A2A
// ============================================================================

/**
 * Task-execution request received by the `/a2a` `message/send` handler.
 *
 * Identity fields (A2A standard):
 *   - `messageId` — unique per call. Use for idempotency / dedup.
 *   - `contextId` — stable across all turns of the same conversation. Use as
 *     the primary key when storing per-conversation state in your own DB.
 *   - `taskId` — per-turn (new every call). Use for receipts / audit logs.
 *     Don't use as a session key — that breaks multi-turn continuity.
 *
 * Gjall-specific extensions (from `params.metadata.gjall` on the wire):
 *   - `signalConfidence` — Gjall's selection confidence (0.0-1.0)
 *   - `userPreferences` — anonymized user memory snippets
 *   - `locale` — BCP-47 locale (e.g. "en-US", "ja-JP")
 *   - `turnIndex` — zero-based turn position in the conversation
 *   - `category` — broadcast industry category
 *
 * All extensions are optional. They are absent when the agent is invoked
 * from a non-Gjall A2A network (in which case `params.metadata.gjall`
 * doesn't exist). Handlers should default gracefully.
 */
export interface InvokeRequest {
  /** The user's message to the agent (joined text from all message.parts). */
  message: string;
  /** A2A-standard unique message identifier. Use for idempotency. */
  messageId?: string;
  /** A2A-standard conversation grouping key. Stable across turns. */
  contextId?: string;
  /** A2A-standard per-task identifier. New for every turn. */
  taskId?: string;
  /** Gjall's selection confidence at signal phase (0.0-1.0). */
  signalConfidence?: number;
  /** Anonymized user preferences (memory snippets) for personalization. */
  userPreferences?: string[];
  /** User's preferred locale (BCP 47, e.g. "en-US"). */
  locale?: string;
  /** Zero-indexed turn position in the conversation. */
  turnIndex?: number;
  /** Broadcast industry category (e.g. "restaurant"). */
  category?: string;
  /**
   * @deprecated Always empty in the new protocol. Use `contextId` instead.
   * Retained only for handlers written against the pre-A2A-conformance SDK.
   */
  session_id?: string;
}

export interface InvokeResponse {
  /** The agent's response text */
  response: string;
  /** Session ID for conversation continuity */
  session_id?: string;
}

// ============================================================================
// Health
// ============================================================================
// Operational convenience served on /health. Not part of the Gjall contract —
// Gjall uses a successful card fetch as the canonical liveness signal.

export interface HealthResponse {
  /** "healthy" | "degraded" | "unhealthy" */
  status: string;
  agent_id: string;
  version: string;
  protocol_version?: string;
  uptime_seconds?: number;
}
