// ============================================================================
// AHP Protocol Types — TypeScript equivalents of apps/api/app/models/ahp.py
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
 * Configuration for creating an AHP agent.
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
// Phase 2: Signal — lightweight, no PII, code-only
// ============================================================================

/**
 * Lightweight task probe sent to candidate agents.
 * Contains ONLY category/intent metadata -- never raw user messages or PII.
 */
export interface SignalRequest {
  task_id: string;
  /** Industry category (e.g. "restaurant") */
  category: string;
  /** Task intent (e.g. "reservation", "inquiry") */
  intent: string;
  /** Capability IDs needed (e.g. ["reservations"]) */
  required_capabilities: string[];
  /** Optional location context (city, region) */
  location_hint?: Record<string, unknown>;
  /** Task urgency: "immediate" | "same_day" | "normal" | "flexible" */
  urgency: string;
  /** Estimated complexity: "simple" | "moderate" | "complex" */
  complexity: string;
}

/**
 * Agent's code-only response to a task signal.
 * Should return in < 100ms (no LLM calls).
 */
export interface SignalResponse {
  agent_id: string;
  /** True if agent can potentially handle this task */
  volunteer: boolean;
  /** Estimated confidence (0.0-1.0) from capability matching */
  confidence: number;
  /** Which required capabilities this agent has */
  matched_capabilities: string[];
  /** Estimated response time if selected */
  estimated_latency_ms?: number;
}

// ============================================================================
// Phase 3: Evaluate — full task, LLM-powered, volunteers only
// ============================================================================

/**
 * Full task evaluation sent only to agents that volunteered via signal.
 * Contains the actual user message.
 */
export interface EvaluateRequest {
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
// Phase 4: Invoke — winner only, via A2A
// ============================================================================

export interface InvokeRequest {
  /** The user's message to the agent */
  message: string;
  /** Session ID for conversation continuity */
  session_id?: string;
}

export interface InvokeResponse {
  /** The agent's response text */
  response: string;
  /** Session ID for conversation continuity */
  session_id?: string;
}

// ============================================================================
// Health + Report
// ============================================================================

export interface HealthResponse {
  /** "healthy" | "degraded" | "unhealthy" */
  status: string;
  agent_id: string;
  version: string;
  protocol_version?: string;
  uptime_seconds?: number;
}

/**
 * Post-task outcome report sent to the agent after completion.
 * Enables reputation scoring and agent learning.
 */
export interface ReportRequest {
  task_id: string;
  agent_id: string;
  /** "success" | "partial" | "failed" | "timeout" */
  outcome: string;
  /** User satisfaction score (0.0-1.0) if available */
  user_satisfaction?: number;
  /** Optional text feedback */
  feedback?: string;
  /** Total task duration in milliseconds */
  duration_ms?: number;
}

export interface ReportResponse {
  received: boolean;
}
