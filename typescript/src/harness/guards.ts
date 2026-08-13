/**
 * The harness guards: ordered, individually-overridable layers around the
 * handler. Cheap rejects (size) run before expensive ones (signature/handler)
 * so forged or oversized floods are shed before they cost anything.
 */

import { parseRate } from "./config.js";
import type { GuardContext, HarnessConfig } from "./config.js";
import { HarnessReject } from "./errors.js";

/**
 * Hard cap on distinct rate-limit buckets so a flood of distinct client IPs
 * cannot grow the tracking map without bound (LRU-evicted past this).
 */
const MAX_RATE_KEYS = 10_000;

/** Monotonic clock in seconds, mirroring Python's `time.monotonic`. */
const monotonicSeconds = (): number => performance.now() / 1000;

export class SizeLimitGuard {
  constructor(private readonly cfg: HarnessConfig) {}

  check(ctx: GuardContext): void {
    const cap = this.cfg.maxMessageBytes;
    if (cap == null) return;
    const size = Buffer.byteLength(ctx.message, "utf-8");
    if (size > cap) {
      throw new HarnessReject({
        httpStatus: 413,
        rpcCode: -32002,
        reason: "message_too_large",
        what: `message is ${size} bytes, limit is ${cap}`,
        why: "oversized payloads are a memory/cost DoS vector",
        fix: `shorten the message or raise serve(max_message_bytes=...) above ${size}`,
        requestId: ctx.requestId,
      });
    }
  }
}

/**
 * In-process sliding-window limiter keyed on the **client IP** — never the
 * contextId, which is unsigned and attacker-controlled: rotating it would mint
 * a fresh bucket per request and bypass the limit entirely. The bucket map is
 * LRU-bounded so a flood of distinct source IPs can't grow memory without
 * bound. Single replica only — distributed limiting is Pillar 3. (Behind a
 * reverse proxy all callers collapse to the proxy IP; the legitimate network
 * caller is a single source, so that is acceptable — raise rateLimit if your
 * proxy fans many real clients into one agent.)
 *
 * Port note: Python guards the compound get→mutate→evict sequence with a
 * mutex because requests run in a threadpool. Node is single-threaded — the
 * whole `check` runs atomically between awaits — so no lock is needed.
 */
export class RateLimitGuard {
  private readonly hits = new Map<string, number[]>();
  private readonly limit: number;
  private readonly window: number;
  private readonly maxKeys: number;
  private readonly clock: () => number;

  constructor(
    private readonly cfg: HarnessConfig,
    clock: () => number = monotonicSeconds,
    maxKeys: number = MAX_RATE_KEYS,
  ) {
    this.clock = clock;
    this.maxKeys = Math.max(1, maxKeys);
    if (cfg.rateLimit) {
      const [limit, window] = parseRate(cfg.rateLimit);
      this.limit = limit;
      this.window = window;
    } else {
      this.limit = 0;
      this.window = 0;
    }
  }

  private key(ctx: GuardContext): string {
    return `ip:${ctx.clientIp || "unknown"}`;
  }

  /** @internal Test hook mirroring Python's `len(guard._hits)`. */
  get bucketCount(): number {
    return this.hits.size;
  }

  check(ctx: GuardContext): void {
    if (!this.cfg.rateLimit) return;
    const now = this.clock();
    const key = this.key(ctx);
    let dq = this.hits.get(key);
    if (dq === undefined) {
      dq = [];
    }
    // Mark recently used (LRU): Map iteration is insertion-ordered, so
    // delete + set moves the bucket to the end.
    this.hits.delete(key);
    this.hits.set(key, dq);
    while (dq.length > 0 && now - dq[0]! > this.window) {
      dq.shift();
    }
    if (dq.length >= this.limit) {
      throw new HarnessReject({
        httpStatus: 429,
        rpcCode: -32003,
        reason: "rate_limited",
        what: `more than ${this.limit} calls per ${Math.trunc(this.window)}s from ${key}`,
        why: "protects the agent's LLM budget from request floods",
        fix: "slow down, or raise serve(rate_limit=...) / set rate_limit=None to disable",
        requestId: ctx.requestId,
      });
    }
    dq.push(now);
    // Bound the key space: evict the least-recently-used bucket past the cap.
    while (this.hits.size > this.maxKeys) {
      const oldest = this.hits.keys().next().value;
      if (oldest === undefined) break;
      this.hits.delete(oldest);
    }
  }
}

export class InputGuard {
  constructor(private readonly cfg: HarnessConfig) {}

  apply(ctx: GuardContext): string {
    let msg = ctx.message;
    for (const validator of this.cfg.inputValidators) {
      msg = validator(msg);
    }
    return msg;
  }
}

/**
 * Truncate a UTF-8 byte buffer to `cap` bytes, DROPPING a partial multi-byte
 * sequence at the cut — mirrors Python's `encoded[:cap].decode("utf-8",
 * errors="ignore")`. (Buffer#toString would substitute U+FFFD instead.) The
 * input is a re-encoded valid string, so only the tail can be damaged.
 */
function truncateUtf8DroppingPartial(encoded: Buffer, cap: number): string {
  let end = Math.min(cap, encoded.length);
  let i = end - 1;
  while (i >= 0 && (encoded[i]! & 0xc0) === 0x80) i--;
  if (i >= 0) {
    const lead = encoded[i]!;
    const seqLen = lead >= 0xf0 ? 4 : lead >= 0xe0 ? 3 : lead >= 0xc0 ? 2 : 1;
    if (seqLen > end - i) end = i;
  }
  return encoded.subarray(0, end).toString("utf-8");
}

export class OutputGuard {
  constructor(private readonly cfg: HarnessConfig) {}

  apply(reply: string): string {
    return this.filter(reply);
  }

  private filter(reply: string): string {
    let out = reply;
    for (const f of this.cfg.outputFilters) {
      out = f(out);
    }
    const cap = this.cfg.maxOutputBytes;
    if (cap != null) {
      const encoded = Buffer.from(out, "utf-8");
      if (encoded.length > cap) {
        out = truncateUtf8DroppingPartial(encoded, cap);
      }
    }
    return out;
  }
}
