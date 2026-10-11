/**
 * Composable harness middleware: secure defaults + escape hatches.
 *
 * The harness wraps the user's handler with an ordered guard pipeline
 * (`Size → Rate → Signature → Input → handler → Output`). Every layer is
 * individually overridable/disable-able via `HarnessConfig`. Nothing here
 * changes the wire/card shape.
 */

import { checkNotice } from "../notice.js";
import { TaskHealth } from "./taskHealth.js";
import type { TaskHealthInit } from "./taskHealth.js";

const RATE_UNIT_SECONDS: Readonly<Record<string, number>> = Object.freeze({
  sec: 1,
  second: 1,
  min: 60,
  minute: 60,
  hour: 3600,
  day: 86400,
});

// Python: sorted(set(_RATE_UNIT_SECONDS)) — rendered Python-list-style so the
// error text matches the Python SDK byte-for-byte.
const RATE_UNIT_LIST = "['day', 'hour', 'min', 'minute', 'sec', 'second']";

/**
 * Parse a `"<n>/<unit>"` rate spec into `[count, windowSeconds]`.
 *
 * Throws an Error naming the accepted grammar — an unknown unit must never
 * fall back to a default window, because a silently mis-read spec is a
 * silently weakened security guard ('10/day' quietly becoming 10/minute).
 */
export function parseRate(spec: string): readonly [number, number] {
  // Python str.partition("/") — split on the FIRST separator only.
  const sepIdx = spec.indexOf("/");
  const n = sepIdx >= 0 ? spec.slice(0, sepIdx) : spec;
  const unit = sepIdx >= 0 ? spec.slice(sepIdx + 1).trim() : "";
  // Object.hasOwn, not a bare bracket lookup: inherited Object.prototype
  // names ('constructor', 'toString', '__proto__', ...) would otherwise pass
  // the undefined gate and bind windowSeconds to a function — Python's
  // `unit not in _RATE_UNIT_SECONDS` has no prototype chain to fall through.
  const windowSeconds = Object.hasOwn(RATE_UNIT_SECONDS, unit)
    ? RATE_UNIT_SECONDS[unit]
    : undefined;
  if (sepIdx < 0 || windowSeconds === undefined) {
    throw new Error(
      `invalid rate_limit '${spec}': expected '<n>/<unit>' with unit one of ` +
        `${RATE_UNIT_LIST} (e.g. '60/min', '1000/day')`,
    );
  }
  const trimmed = n.trim();
  if (!/^[+-]?\d+$/.test(trimmed)) {
    throw new Error(
      `invalid rate_limit '${spec}': '${trimmed}' is not an integer count ` +
        "(expected e.g. '60/min')",
    );
  }
  const count = Number.parseInt(trimmed, 10);
  if (count <= 0) {
    throw new Error(`invalid rate_limit '${spec}': count must be positive`);
  }
  return [count, windowSeconds];
}

export type SignatureMode = "auto" | "open" | "warn" | "strict";
export type InputValidator = (message: string) => string;
export type OutputFilter = (reply: string) => string;

export interface HarnessConfigInit {
  /** 1 MB hard cap on the raw HTTP body. */
  maxBodyBytes?: number | null;
  /** 256 KB on the extracted message; null disables. */
  maxMessageBytes?: number | null;
  /** "<n>/<sec|min|hour|day>"; null disables. */
  rateLimit?: string | null;
  signatureMode?: SignatureMode;
  issuerDid?: string;
  inputValidators?: readonly InputValidator[];
  outputFilters?: readonly OutputFilter[];
  maxOutputBytes?: number | null;
  nonceCacheTtlS?: number;
  /** The agent's public URL; required for signatureMode 'strict'. */
  publicUrl?: string | null;
  /**
   * Mount prefix this agent is served under, when a proxy strips it before
   * the request arrives (`/agents/collectbot`). Python reads the equivalent
   * off the ASGI scope; a bare Node server has no such channel, so it has to
   * be declared. Only consulted when `publicUrl` carries no path of its own.
   */
  rootPath?: string | null;
  /** Auto-inject consented cross-session memory (L3) into the message. */
  autoRecall?: boolean;
  /**
   * Let ANY model say what it needs with no tool wired: the instruction is
   * appended to the customer's message and a GJALLAR_NEED line in the reply
   * ends the invocation asking for it (see needs.ts). null (unset) leaves the
   * choice to the entrypoint: serve/buildAgent/defineAgent turn it on;
   * GjallarAgent used directly leaves it off, because it changes the message
   * an existing handler sees. true or false decides everywhere. (A false
   * default here once switched the simple API's protocol off whenever a
   * harness was passed for any other setting.)
   */
  autoNeeds?: boolean | null;
  /**
   * Say above each task's message that it comes from Gjallar and that the
   * rules the developer gave for Gjallar messages apply (see notice.ts).
   * true is the SDK's wording, a string the developer's own, false none.
   * null (unset) leaves it to the entrypoint, as autoNeeds:
   * serve/buildAgent/defineAgent turn it on; GjallarAgent used directly
   * leaves it off.
   */
  gjallarNotice?: boolean | string | null;
  /**
   * Decline Gjallar's "can you do this?" while this agent's recent tasks keep
   * failing (see taskHealth.ts). `null` switches it off.
   */
  taskHealth?: TaskHealthInit | null;
}

/**
 * The policy a `taskHealth` option names: `null` switches task health off and
 * `undefined` keeps the defaults. Anything but a `TaskHealth` or its init
 * object is refused, as Python refuses anything but a `TaskHealth` or `None`:
 * a `false` meant as "off" must not quietly leave it on.
 */
function taskHealthFrom(value: unknown): TaskHealth | null {
  if (value === null) return null;
  if (value === undefined) return new TaskHealth();
  if (value instanceof TaskHealth) return value;
  const prototype = typeof value === "object" ? Object.getPrototypeOf(value) : undefined;
  if (prototype === Object.prototype || prototype === null) {
    return new TaskHealth(value as TaskHealthInit);
  }
  throw new TypeError("invalid task_health: expected a TaskHealth or null");
}

/**
 * Tunable, secure-by-default policy for the harness pipeline.
 *
 * `signatureMode` `"auto"` resolves to `strict` for declared real deployments
 * (publicUrl set) and `warn` for local dev, so `gjallar dev` stays
 * frictionless while real deployments are protected. Pass `"open"` to disable
 * verification entirely.
 */
export class HarnessConfig {
  readonly maxBodyBytes: number | null;
  readonly maxMessageBytes: number | null;
  readonly rateLimit: string | null;
  readonly signatureMode: SignatureMode;
  readonly issuerDid: string;
  readonly inputValidators: readonly InputValidator[];
  readonly outputFilters: readonly OutputFilter[];
  readonly maxOutputBytes: number | null;
  readonly nonceCacheTtlS: number;
  readonly publicUrl: string | null;
  readonly rootPath: string | null;
  readonly autoRecall: boolean;
  readonly autoNeeds: boolean | null;
  readonly gjallarNotice: boolean | string | null;
  readonly taskHealth: TaskHealth | null;

  constructor(init: HarnessConfigInit = {}) {
    this.maxBodyBytes = init.maxBodyBytes !== undefined ? init.maxBodyBytes : 1_048_576;
    this.maxMessageBytes = init.maxMessageBytes !== undefined ? init.maxMessageBytes : 262_144;
    this.rateLimit = init.rateLimit !== undefined ? init.rateLimit : "60/min";
    this.signatureMode = init.signatureMode ?? "auto";
    this.issuerDid = init.issuerDid ?? "did:web:gjallarai.com";
    this.inputValidators = init.inputValidators ?? [];
    this.outputFilters = init.outputFilters ?? [];
    this.maxOutputBytes = init.maxOutputBytes !== undefined ? init.maxOutputBytes : 65_536;
    this.nonceCacheTtlS = init.nonceCacheTtlS ?? 300;
    this.publicUrl = init.publicUrl !== undefined ? init.publicUrl : null;
    this.rootPath = init.rootPath !== undefined ? init.rootPath : null;
    this.autoRecall = init.autoRecall ?? true;
    this.autoNeeds = init.autoNeeds ?? null;
    this.gjallarNotice = init.gjallarNotice ?? null;
    this.taskHealth = taskHealthFrom(init.taskHealth);

    checkNotice(this.gjallarNotice);
    // Fail at construction, not first request: a typo'd rate spec would
    // otherwise surface as a per-request 500 that never mentions
    // rate_limit, and a scheme-less public_url would flip auto→strict
    // while deriving an EMPTY agentDid — strict mode then rejects every
    // legitimate proof with a misleading 'agentDid mismatch' (self-DoS).
    if (this.rateLimit) {
      parseRate(this.rateLimit);
    }
    if (this.publicUrl) {
      let valid = false;
      try {
        const parsed = new URL(this.publicUrl);
        valid = (parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.hostname !== "";
      } catch {
        valid = false;
      }
      if (!valid) {
        throw new Error(
          `invalid public_url '${this.publicUrl}': must be an absolute ` +
            "http(s) URL (e.g. 'https://your-agent.example.com') — the " +
            "signature agentDid binding derives from its hostname",
        );
      }
    }
    Object.freeze(this);
  }
}

/**
 * Structural stand-in for `models.AgentContext` — the harness only reads `taskId`,
 * and a structural type avoids a compile-time dependency on models.ts (owned
 * by another module). Python types this field `Any`.
 */
export interface AgentContextLike {
  readonly contextId: string;
  readonly taskId: string;
  /** The call's `message.messageId`, which a 1.0 invocation proof binds. */
  readonly messageId?: string;
}

/**
 * Per-invocation context handed to each guard. `message` is reassigned by the
 * pipeline after `InputGuard` (and auto-recall); `ctx` may be `null` for
 * guard unit tests.
 */
export interface GuardContext {
  message: string;
  readonly agentContext: AgentContextLike | null;
  readonly clientIp: string;
  readonly gjallarMeta: Record<string, unknown>;
  readonly requestId: string;
}
