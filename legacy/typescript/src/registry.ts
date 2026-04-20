// ============================================================================
// Registry client — submit an agent card to the AgentHub network.
// ============================================================================
//
// Closes the onboarding gap: developers no longer need to find
// /api/v1/registry/apply and hand-write the JSON body. One SDK call.
//
//   import { register } from "@agenthub/sdk";
//
//   const status = await register({
//     cardUrl: "https://myagent.example.com/.well-known/agenthub.json",
//     contactEmail: "ops@example.com",
//   });

const DEFAULT_BASE_URL = "https://api.agenthub.network";

export interface RegistrationStatus {
  id: string;
  status: "pending_review" | "needs_fixes" | "active" | "rejected" | "suspended";
  created_at?: string;
  verification_checks?: Record<string, unknown>;
  rejection_reason?: string;
}

export class RegistrationError extends Error {
  readonly statusCode: number;
  readonly body: string;
  constructor(statusCode: number, body: string) {
    super(`Registry rejected submission (${statusCode}): ${body}`);
    this.statusCode = statusCode;
    this.body = body;
    this.name = "RegistrationError";
  }
}

export interface RegisterOptions {
  /** Publicly reachable URL where your agent's card is served. */
  cardUrl: string;
  /** Email AgentHub can use to report verification issues. */
  contactEmail: string;
  /** Base URL of the AgentHub API. Defaults to production. */
  baseUrl?: string;
  /** Optional injected fetch implementation (useful in tests). */
  fetch?: typeof globalThis.fetch;
  /** HTTP timeout in milliseconds. */
  timeoutMs?: number;
}

function withTimeout(ms: number): { signal: AbortSignal; cancel: () => void } {
  const controller = new AbortController();
  const handle = setTimeout(() => controller.abort(), ms);
  return { signal: controller.signal, cancel: () => clearTimeout(handle) };
}

export async function register(opts: RegisterOptions): Promise<RegistrationStatus> {
  const baseUrl = (opts.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
  const fetchImpl = opts.fetch ?? globalThis.fetch;
  const { signal, cancel } = withTimeout(opts.timeoutMs ?? 30_000);
  try {
    const res = await fetchImpl(`${baseUrl}/api/v1/registry/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        agent_card_url: opts.cardUrl,
        contact_email: opts.contactEmail,
      }),
      signal,
    });
    if (!res.ok) {
      const body = await res.text();
      throw new RegistrationError(res.status, body);
    }
    return (await res.json()) as RegistrationStatus;
  } finally {
    cancel();
  }
}

export interface StatusOptions {
  registrationId: string;
  baseUrl?: string;
  fetch?: typeof globalThis.fetch;
  timeoutMs?: number;
}

export async function getRegistrationStatus(
  opts: StatusOptions,
): Promise<RegistrationStatus> {
  const baseUrl = (opts.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
  const fetchImpl = opts.fetch ?? globalThis.fetch;
  const { signal, cancel } = withTimeout(opts.timeoutMs ?? 10_000);
  try {
    const res = await fetchImpl(
      `${baseUrl}/api/v1/registry/status/${encodeURIComponent(opts.registrationId)}`,
      { method: "GET", signal },
    );
    if (!res.ok) {
      const body = await res.text();
      throw new RegistrationError(res.status, body);
    }
    return (await res.json()) as RegistrationStatus;
  } finally {
    cancel();
  }
}
