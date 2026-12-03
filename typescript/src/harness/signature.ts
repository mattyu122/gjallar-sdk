/**
 * SignatureGate — verify the network's invocationProof before the handler runs.
 *
 * Modes:
 *   open   — skip verification entirely (explicit opt-out).
 *   warn   — verify; on failure log a warning and allow (safe rollout / dev).
 *   strict — verify; on failure throw HarnessReject(401).
 *   auto   — decided from the AGENT'S OWN CONFIG, never the caller's socket IP:
 *              publicUrl set   → strict   (a declared real deployment; fail closed)
 *              publicUrl unset → warn     (local dev; can't bind-check anyway)
 *
 * Why not infer "localhost" from the request's client host? Behind a same-host
 * reverse proxy (nginx/Caddy/ALB/sidecar → the app over loopback — the standard
 * production topology) the socket peer is 127.0.0.1 for ALL traffic, including
 * remote attacks, so an IP-based downgrade fails OPEN. The agent's own
 * `publicUrl` is the trustworthy signal of intent and is already required for
 * the agentDid binding.
 *
 * Port note: Python has a `crypto_missing` strict-mode reject (HTTP 500,
 * rpc -32001) for when the optional `cryptography` package is absent. Node's
 * built-in `node:crypto` always provides Ed25519, so that branch is not
 * applicable in this port — strict mode can always verify.
 */

import type { GuardContext, HarnessConfig } from "./config.js";
import { pyTruthy } from "../cli-shared.js";
import { logger } from "../logger.js";
import { HarnessReject } from "./errors.js";
import {
  REFRESH_REASONS,
  didWebFromUrl,
  refreshIssuerKeys,
  resolveIssuerKeys,
  verifyInvocationProof,
} from "../signing.js";

/** Monotonic clock in seconds, mirroring Python's `time.monotonic`. */
const monotonicSeconds = (): number => performance.now() / 1000;

export interface NonceCacheOptions {
  ttlS?: number;
  maxSize?: number;
  clock?: () => number;
}

/**
 * Bounded, TTL-evicting replay cache. Prevents the unbounded-set memory DoS
 * while keeping replay rejection within the freshness window.
 *
 * NOTE: replay is blocked only within `ttlS` and only within one process —
 * a captured proof can be replayed after the TTL lapses, after a restart, or
 * against a sibling replica, because the proof carries no *signed* freshness
 * field (the outer `created` is unsigned, hence untrusted). A signed
 * iat/exp from the producer + shared storage is the durable fix (Pillar 3,
 * coordinated). This matches the rate limiter's single-replica caveat.
 *
 * Port note: Python wraps every operation in a mutex because requests run in a
 * server threadpool. Node is single-threaded, so no lock is needed — but
 * `addIfAbsent` remains the ONE check-and-record step so callers can never
 * interleave a check and an add across an await boundary (the same TOCTOU the
 * Python lock closes).
 */
export class NonceCache {
  private readonly d = new Map<string, number>();
  private readonly ttl: number;
  private readonly max: number;
  private readonly clock: () => number;

  constructor(opts: NonceCacheOptions = {}) {
    this.ttl = Math.max(1, opts.ttlS ?? 300);
    this.max = Math.max(1, opts.maxSize ?? 100_000);
    this.clock = opts.clock ?? monotonicSeconds;
  }

  /** @internal Test hook mirroring Python's `len(cache._d)`. */
  get size(): number {
    return this.d.size;
  }

  private evict(now: number): void {
    // Map iteration is insertion-ordered; entries were inserted in time order,
    // so evict from the front until the first fresh entry.
    for (const [nonce, ts] of this.d) {
      if (now - ts > this.ttl) {
        this.d.delete(nonce);
      } else {
        break;
      }
    }
  }

  /** Python `__contains__`. */
  has(nonce: string): boolean {
    this.evict(this.clock());
    return this.d.has(nonce);
  }

  add(nonce: string): void {
    this.addInternal(nonce, this.clock(), false);
  }

  /**
   * Record `nonce` and return true, or false if already seen.
   *
   * The single atomic step replay protection needs — check-then-add as two
   * separate calls lets interleaved callers slip past the check.
   */
  addIfAbsent(nonce: string): boolean {
    const now = this.clock();
    this.evict(now);
    if (this.d.has(nonce)) {
      return false;
    }
    this.addInternal(nonce, now, true);
    return true;
  }

  private addInternal(nonce: string, now: number, evicted: boolean): void {
    if (!evicted) {
      this.evict(now);
    }
    // delete + set = Python's `move_to_end` (Map keeps insertion order).
    this.d.delete(nonce);
    this.d.set(nonce, now);
    while (this.d.size > this.max) {
      const oldest = this.d.keys().next().value;
      if (oldest === undefined) break;
      this.d.delete(oldest);
    }
  }
}

/** Injectable issuer-key resolution (the test seam mirroring Python's
 * monkeypatch of `gjallar.signing.resolve_issuer_keys`). The gate trusts
 * exactly the key it returns and never refreshes it. */
export type IssuerKeyResolver = (issuerDid: string) => Uint8Array | Promise<Uint8Array>;

export interface SignatureGateDeps {
  resolveIssuerKey?: IssuerKeyResolver;
  /** Monotonic seconds for the issuer-key caches (their TTLs and the
   * refresh interval); `performance.now() / 1000` when omitted. */
  readonly clock?: () => number;
}

export class SignatureGate {
  private readonly cfg: HarnessConfig;
  /** Kept for parity with the Python constructor; unused by the gate itself. */
  private readonly agent: unknown;
  private readonly nonces: NonceCache;
  private readonly injectedResolver: IssuerKeyResolver | undefined;
  private readonly clock: (() => number) | undefined;
  private warnedUnenforced = false;

  constructor(cfg: HarnessConfig, agent: unknown = null, deps: SignatureGateDeps = {}) {
    this.cfg = cfg;
    this.agent = agent;
    this.nonces = new NonceCache({ ttlS: cfg.nonceCacheTtlS });
    this.injectedResolver = deps.resolveIssuerKey;
    this.clock = deps.clock;
  }

  private mode(): string {
    if (this.cfg.signatureMode !== "auto") {
      return this.cfg.signatureMode;
    }
    // Decide from the agent's own config — never the caller's IP.
    if (this.cfg.publicUrl) {
      return "strict";
    }
    if (!this.warnedUnenforced) {
      logger.warning(
        "signature_mode=auto but public_url is unset → signatures " +
          "are NOT enforced (warn mode). Set public_url=... (or " +
          "signature_mode='strict') to reject unsigned/forged calls in production.",
      );
      this.warnedUnenforced = true;
    }
    return "warn";
  }

  /** This agent's own did:web, from publicUrl; "" when it is unset. The
   * proof's agentDid and a consent receipt's aud must both equal it. */
  agentDid(): string {
    return didWebFromUrl(this.cfg.publicUrl || "");
  }

  /** Every key the gate trusts for the issuer, through the same resolver it
   * checks proofs with (the consent receipt is verified with them; see
   * guard.ts). */
  async issuerKeys(): Promise<readonly Uint8Array[]> {
    if (this.injectedResolver !== undefined) return [await this.injectedResolver(this.cfg.issuerDid)];
    return resolveIssuerKeys(this.cfg.issuerDid, { clock: this.clock });
  }

  /** The first of `issuerKeys()`. */
  async issuerKey(): Promise<Uint8Array> {
    return (await this.issuerKeys())[0]!;
  }

  /** The keys trusted after re-fetching the issuer's did.json; empty for an
   * injected resolver, which is never refreshed. */
  private async refreshedKeys(): Promise<readonly Uint8Array[]> {
    if (this.injectedResolver !== undefined) return [];
    return refreshIssuerKeys(this.cfg.issuerDid, { clock: this.clock });
  }

  /**
   * The part of `check` that needs no I/O, cheap enough to run before a call
   * waits for anything: true when the call carries a proof still to be
   * verified.
   *
   * False when nothing is left to verify: open mode, or warn mode letting
   * through a call whose proof is missing or could never verify for this
   * agent. Strict mode refuses those, as `check` does. A proof could never
   * verify when it or its claims are not objects, its proofValue is not a
   * non-empty string, its claims name another agent's DID, or its verificationMethod names an
   * issuer other than the configured one (a proof that names none is left to
   * the signature).
   */
  checkShape(ctx: GuardContext): boolean {
    const mode = this.mode();
    if (mode === "open") return false;

    // Python rejects here with reason "crypto_missing" (HTTP 500) when strict
    // mode has no `cryptography` package. Node always has node:crypto — N/A.

    // Strict requires publicUrl so the agentDid binding is meaningful — a
    // missing one yields an empty did that can never match a real proof
    // (silent self-DoS). Fail loudly with a config diagnostic instead.
    if (mode === "strict" && !this.cfg.publicUrl) {
      throw new HarnessReject({
        httpStatus: 500,
        rpcCode: -32001,
        reason: "public_url_required",
        what: "signature_mode='strict' requires public_url to be set",
        why: "the agentDid binding derives from public_url; without it no proof can match",
        fix: "pass public_url='https://your-agent.example.com' (your card's public URL)",
        requestId: ctx.requestId,
      });
    }

    const proof = (ctx.gjallarMeta ?? {})["invocationProof"];
    // Python's `not proof`: an empty object or array is no proof either.
    if (!pyTruthy(proof)) {
      return this.failOrWarn(
        mode,
        "missing_proof",
        "request carried no invocationProof",
        "an unsigned call may be a spoofer harvesting your LLM budget",
        "ensure the call originates from the Gjallar network, or set signature_mode='warn'/'open'",
        ctx,
      );
    }
    const problem = this.shapeProblem(proof);
    if (problem !== null) return this.rejectProof(mode, problem, ctx);
    return true;
  }

  /** Why `proof` could never verify for this agent, or null. */
  private shapeProblem(proof: unknown): string | null {
    if (!isPlainObject(proof)) return "malformed proof";
    const claims = proof["claims"];
    const signature = proof["proofValue"];
    if (!isPlainObject(claims) || typeof signature !== "string" || !signature) return "malformed proof";
    if (claims["agentDid"] !== this.agentDid()) return "agentDid mismatch";
    const method = proof["verificationMethod"];
    if (method != null && (typeof method !== "string" || method.split("#", 1)[0] !== this.cfg.issuerDid)) {
      return "issuer mismatch";
    }
    return null;
  }

  /**
   * Verify the call's invocation proof per the mode. Throws HarnessReject
   * where the mode refuses the call; otherwise returns the verdict: true only
   * when a proof was actually verified (never in open mode, nor for a call
   * warn mode let through unverified). Guarded tools act only on true.
   */
  async check(ctx: GuardContext): Promise<boolean> {
    if (!this.checkShape(ctx)) return false;
    const mode = this.mode();
    const proof = ctx.gjallarMeta["invocationProof"] as Record<string, unknown>;

    let keys: readonly Uint8Array[];
    try {
      keys = await this.issuerKeys();
    } catch (exc) {
      // strict must fail closed
      return this.failOrWarn(
        mode,
        "issuer_unresolved",
        `could not resolve issuer key for ${this.cfg.issuerDid}: ${
          exc instanceof Error ? exc.message : String(exc)
        }`,
        "without the canonical key the proof cannot be trusted",
        "check network access to the issuer DID, or set signature_mode='warn'",
        ctx,
      );
    }

    // The call's ids, which the proof's binding claims must equal: taskId
    // (legacy proofs, and 1.0 continuations) and messageId (1.0 proofs).
    const taskId = ctx.agentContext?.taskId ?? "";
    const messageId = ctx.agentContext?.messageId ?? "";
    const verify = (trusted: readonly Uint8Array[]) =>
      verifyInvocationProof(proof, {
        message: ctx.message,
        taskId,
        messageId,
        agentDid: this.agentDid(),
        resolvedKeys: trusted,
        seenNonces: this.nonces,
      });
    let res = verify(keys);
    if (!res.ok && REFRESH_REASONS.has(res.reason ?? "")) {
      // Gjallar may have rotated its key since did.json was cached. A key
      // failure is refused before the nonce is recorded, so the same proof
      // can be checked again against the refreshed keys.
      const fresh = await this.refreshedKeys();
      if (fresh.length > 0 && !sameKeys(fresh, keys)) res = verify(fresh);
    }
    if (!res.ok) return this.rejectProof(mode, res.reason || "invalid_signature", ctx);
    return true;
  }

  /** A proof that failed a check, by the mode: refused, or let through (false). */
  private rejectProof(mode: string, reason: string, ctx: GuardContext): boolean {
    return this.failOrWarn(
      mode,
      reason,
      `invocationProof rejected: ${reason}`,
      "an attacker could self-sign with their own key, or replay a captured proof",
      "ensure the call is a genuine Gjallar invocation, or set signature_mode='warn'",
      ctx,
    );
  }

  /** Throws the 401 in strict mode; logs and returns false in warn mode. */
  private failOrWarn(
    mode: string,
    reason: string,
    what: string,
    why: string,
    fix: string,
    ctx: GuardContext,
  ): false {
    if (mode === "warn") {
      logger.warning(`signature ${reason} (allowed in warn mode) req=${ctx.requestId}`);
      return false;
    }
    throw new HarnessReject({
      httpStatus: 401,
      rpcCode: -32001,
      reason,
      what,
      why,
      fix,
      requestId: ctx.requestId,
    });
  }
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function sameKeys(a: readonly Uint8Array[], b: readonly Uint8Array[]): boolean {
  return a.length === b.length && a.every((key, i) => Buffer.from(key).equals(Buffer.from(b[i]!)));
}
