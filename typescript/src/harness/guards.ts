/**
 * The harness guards: ordered, individually-overridable layers around the
 * handler. Cheap rejects (size) run before expensive ones (signature/handler)
 * so forged or oversized floods are shed before they cost anything.
 */

import { parseRate } from "./config.js";
import type { GuardContext, HarnessConfig } from "./config.js";
import { EmptyReply, HarnessReject } from "./errors.js";
import type { HarnessRejectInit } from "./errors.js";

/**
 * Hard cap on distinct rate-limit buckets so a flood of distinct client IPs
 * cannot grow the tracking map without bound (LRU-evicted past this).
 */
const MAX_RATE_KEYS = 10_000;

/**
 * The buckets a call is charged to, each at `rateLimit`: the caller's IP, or
 * Gjallar's own two for a call whose invocation proof verified. A 429 names
 * its bucket in `data.bucket`.
 */
export const IP_BUCKET = "ip";
export const GJALLAR_TASK_BUCKET = "gjallar:task";
export const GJALLAR_EVAL_BUCKET = "gjallar:eval";

/** The rate guard's 429, naming the bucket the call was charged to. */
export class RateLimited extends HarnessReject {
  readonly bucket: string;

  constructor(init: HarnessRejectInit & { readonly bucket: string }) {
    super(init);
    this.name = "RateLimited";
    this.bucket = init.bucket;
  }
}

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
 * a fresh bucket per request and bypass the limit entirely. A call whose
 * invocation proof verified is Gjallar's, and is charged to Gjallar's own
 * bucket for its kind instead, so a flood from an address Gjallar shares (a
 * proxy, a NAT) cannot lock Gjallar out. The bucket map is LRU-bounded so a
 * flood of distinct source IPs can't grow memory without bound. Single
 * replica only — distributed limiting is Pillar 3. (Behind a reverse proxy
 * all unsigned callers collapse to the proxy IP — raise rateLimit if your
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

  private key(ctx: GuardContext, bucket: string): string {
    return bucket === IP_BUCKET ? `ip:${ctx.clientIp || "unknown"}` : bucket;
  }

  /** @internal Test hook mirroring Python's `len(guard._hits)`. */
  get bucketCount(): number {
    return this.hits.size;
  }

  /** Charge the call to `bucket`, or throw `RateLimited` naming it. */
  check(ctx: GuardContext, bucket: string = IP_BUCKET): void {
    if (!this.cfg.rateLimit) return;
    const now = this.clock();
    const key = this.key(ctx, bucket);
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
      throw new RateLimited({
        httpStatus: 429,
        rpcCode: -32003,
        reason: "rate_limited",
        what: `more than ${this.limit} calls per ${Math.trunc(this.window)}s from ${key}`,
        why: "protects the agent's LLM budget from request floods",
        fix: "slow down, or raise serve(rate_limit=...) / set rate_limit=None to disable",
        requestId: ctx.requestId,
        bucket,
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

/**
 * What a blank reply is made of: Python's `str.isspace` set, 29 code points,
 * pinned by ../../../tests/vectors/blank_replies.json. Spelled out because
 * JavaScript's `\s` disagrees on six of them (it misses U+001C..U+001F and
 * U+0085 and counts U+FEFF).
 */
export const BLANK_CHARACTERS =
  "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680" +
  "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a" +
  "\u2028\u2029\u202f\u205f\u3000";

const BLANK = new Set(BLANK_CHARACTERS);

function isBlank(reply: string): boolean {
  for (const c of reply) if (!BLANK.has(c)) return false;
  return true;
}

// A surrogate with no partner: a high one not followed by a low one, or a low
// one not preceded by a high one.
const LONE_SURROGATE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/g;

export class OutputGuard {
  constructor(private readonly cfg: HarnessConfig) {}

  /**
   * The reply as filtered and capped; throws `EmptyReply` when nothing but
   * whitespace is left, which is a failed answer, not a quiet one.
   */
  apply(reply: string): string {
    const out = this.filter(reply);
    if (isBlank(out)) throw new EmptyReply();
    return out;
  }

  private filter(reply: string): string {
    let out = reply;
    for (const f of this.cfg.outputFilters) {
      out = f(out);
    }
    // The wire carries UTF-8, which has no lone surrogate: what a JSON escape
    // left in the text becomes U+FFFD, whether or not the cap then cuts, as
    // in the Python SDK.
    out = out.replace(LONE_SURROGATE, "\ufffd");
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
