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
import { logger } from "../logger.js";
import { HarnessReject } from "./errors.js";
import { didWebFromUrl, resolveIssuerKey, verifyInvocationProof } from "../signing.js";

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
 * monkeypatch of `gjallar.signing.resolve_issuer_key`). */
export type IssuerKeyResolver = (issuerDid: string) => Uint8Array | Promise<Uint8Array>;

export interface SignatureGateDeps {
  resolveIssuerKey?: IssuerKeyResolver;
}

export class SignatureGate {
  private readonly cfg: HarnessConfig;
  /** Kept for parity with the Python constructor; unused by the gate itself. */
  private readonly agent: unknown;
  private readonly nonces: NonceCache;
  private readonly resolveKey: IssuerKeyResolver;
  private warnedUnenforced = false;

  constructor(cfg: HarnessConfig, agent: unknown = null, deps: SignatureGateDeps = {}) {
    this.cfg = cfg;
    this.agent = agent;
    this.nonces = new NonceCache({ ttlS: cfg.nonceCacheTtlS });
    this.resolveKey = deps.resolveIssuerKey ?? ((did) => resolveIssuerKey(did));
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

  /** The issuer's key, through the same resolver the gate checks proofs with
   * (the consent receipt is verified with it; see guard.ts). */
  async issuerKey(): Promise<Uint8Array> {
    return this.resolveKey(this.cfg.issuerDid);
  }

  /**
   * Verify the call's invocation proof per the mode. Throws HarnessReject
   * where the mode refuses the call; otherwise returns the verdict: true only
   * when a proof was actually verified (never in open mode, nor for a call
   * warn mode let through unverified). Guarded tools act only on true.
   */
  async check(ctx: GuardContext): Promise<boolean> {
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
    if (!proof) {
      this.failOrWarn(
        mode,
        "missing_proof",
        "request carried no invocationProof",
        "an unsigned call may be a spoofer harvesting your LLM budget",
        "ensure the call originates from the Gjallar network, or set signature_mode='warn'/'open'",
        ctx,
      );
      return false;
    }

    let key: Uint8Array;
    try {
      key = await this.resolveKey(this.cfg.issuerDid);
    } catch (exc) {
      // strict must fail closed
      this.failOrWarn(
        mode,
        "issuer_unresolved",
        `could not resolve issuer key for ${this.cfg.issuerDid}: ${
          exc instanceof Error ? exc.message : String(exc)
        }`,
        "without the canonical key the proof cannot be trusted",
        "check network access to the issuer DID, or set signature_mode='warn'",
        ctx,
      );
      return false;
    }

    // The call's ids, which the proof's binding claims must equal: taskId
    // (legacy proofs, and 1.0 continuations) and messageId (1.0 proofs).
    const taskId = ctx.agentContext?.taskId ?? "";
    const messageId = ctx.agentContext?.messageId ?? "";
    const res = verifyInvocationProof(proof as Record<string, unknown>, {
      message: ctx.message,
      taskId,
      messageId,
      agentDid: this.agentDid(),
      resolvedKey: key,
      seenNonces: this.nonces,
    });
    if (!res.ok) {
      this.failOrWarn(
        mode,
        res.reason || "invalid_signature",
        `invocationProof rejected: ${res.reason}`,
        "an attacker could self-sign with their own key, or replay a captured proof",
        "ensure the call is a genuine Gjallar invocation, or set signature_mode='warn'",
        ctx,
      );
      return false;
    }
    return true;
  }

  private failOrWarn(
    mode: string,
    reason: string,
    what: string,
    why: string,
    fix: string,
    ctx: GuardContext,
  ): void {
    if (mode === "warn") {
      logger.warning(`signature ${reason} (allowed in warn mode) req=${ctx.requestId}`);
      return;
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
