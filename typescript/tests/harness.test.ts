/**
 * Harness guard tests: size, rate, input, output, the reject shape, config
 * validation, NonceCache, SignatureGate mode rules, and the composed
 * pipeline. Mirrors ../tests/test_harness_guards.py plus the gate-level
 * assertions of ../tests/test_signature_verify.py (Task 16 / red-team fixes),
 * exercised against SignatureGate/composePipeline directly instead of the
 * HTTP server (owned by another module).
 */

import {
  createPrivateKey,
  createPublicKey,
  generateKeyPairSync,
  randomUUID,
  sign as cryptoSign,
} from "node:crypto";
import type { KeyObject } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GuardContext, HarnessConfig, AgentContextLike, parseRate } from "../src/harness/config.js";
import type { SignatureMode } from "../src/harness/config.js";
import {
  AGENT_REFUSAL_RPC_CODE,
  AgentRefusal,
  EMPTY_REPLY_CLASS,
  EmptyReply,
  HarnessReject,
} from "../src/harness/errors.js";
import {
  BLANK_CHARACTERS,
  GJALLAR_EVAL_BUCKET,
  GJALLAR_TASK_BUCKET,
  IP_BUCKET,
  InputGuard,
  OutputGuard,
  RateLimitGuard,
  RateLimited,
  SizeLimitGuard,
} from "../src/harness/guards.js";
import { NonceCache, SignatureGate } from "../src/harness/signature.js";
import { composePipeline } from "../src/harness/pipeline.js";
import type { PipelineAgent } from "../src/harness/pipeline.js";
import { extractEd25519KeyFromDid, hashContent, jcsCanonical } from "../src/signing.js";

const VEC = JSON.parse(
  readFileSync(new URL("../../tests/vectors/invocation_proof.json", import.meta.url), "utf-8"),
) as {
  message: string;
  task_id: string;
  agent_did: string;
  did_document: Record<string, unknown>;
  invocationProof: Record<string, unknown>;
};

// history.ts is owned by another porting task; the auto-recall pipeline path
// imports it lazily, so those specific tests are skipped until it lands.
const HISTORY_LANDED = existsSync(new URL("../src/history.ts", import.meta.url));

function ctx(
  message: string,
  opts: { ip?: string; ctx?: AgentContextLike | null; meta?: Record<string, unknown>; requestId?: string } = {},
): GuardContext {
  return {
    message,
    agentContext: opts.ctx ?? null,
    clientIp: opts.ip ?? "1.2.3.4",
    gjallarMeta: opts.meta ?? {},
    requestId: opts.requestId ?? "r1",
  };
}

async function expectReject(p: Promise<unknown> | (() => unknown)): Promise<HarnessReject> {
  try {
    if (typeof p === "function") {
      await p();
    } else {
      await p;
    }
  } catch (exc) {
    expect(exc).toBeInstanceOf(HarnessReject);
    return exc as HarnessReject;
  }
  throw new Error("expected HarnessReject, nothing was thrown");
}

afterEach(() => {
  vi.restoreAllMocks();
});

// --- Task 8: HarnessReject ---------------------------------------------------

describe("HarnessReject", () => {
  it("carries what/why/fix + request id", () => {
    const e = new HarnessReject({
      httpStatus: 413,
      rpcCode: -32002,
      reason: "too_large",
      what: "message exceeds 256KB",
      why: "memory/cost DoS risk",
      fix: "reduce message size or raise max_message_bytes",
      requestId: "r1",
    });
    expect(e.httpStatus).toBe(413);
    expect(e.reason).toBe("too_large");
    expect(e.what).toBeTruthy();
    expect(e.why).toBeTruthy();
    expect(e.fix).toBeTruthy();
    expect(e.requestId).toBe("r1");
    // Python __str__ shape
    expect(String(e)).toContain("too_large: message exceeds 256KB (why: memory/cost DoS risk; fix: reduce message size or raise max_message_bytes)");
  });
});

// --- Task 9: size ------------------------------------------------------------

describe("SizeLimitGuard", () => {
  it("rejects oversized messages", async () => {
    const guard = new SizeLimitGuard(new HarnessConfig({ maxMessageBytes: 10 }));
    const e = await expectReject(() => guard.check(ctx("x".repeat(11))));
    expect(e.httpStatus).toBe(413);
    expect(e.reason).toBe("message_too_large");
  });

  it("allows within limit and when disabled", () => {
    new SizeLimitGuard(new HarnessConfig({ maxMessageBytes: 10 })).check(ctx("short"));
    new SizeLimitGuard(new HarnessConfig({ maxMessageBytes: null })).check(ctx("x".repeat(10_000)));
  });

  it("counts utf-8 bytes, not characters", async () => {
    const guard = new SizeLimitGuard(new HarnessConfig({ maxMessageBytes: 5 }));
    await expectReject(() => guard.check(ctx("ああ"))); // 6 bytes, 2 chars
  });
});

// --- Task 10: rate -----------------------------------------------------------

describe("RateLimitGuard", () => {
  it("blocks after the budget, keyed by IP", async () => {
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "2/min" }), () => 0);
    const c = ctx("m", { ip: "9.9.9.9" });
    guard.check(c);
    guard.check(c);
    const e = await expectReject(() => guard.check(c));
    expect(e.httpStatus).toBe(429);
    expect(e.reason).toBe("rate_limited");
  });

  it("is disabled when rateLimit is null", () => {
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: null }));
    for (let i = 0; i < 1000; i++) guard.check(ctx("m"));
  });

  it("lets calls through after the window expires", () => {
    const ticks = [0, 0, 120]; // third call is past a 60s window
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "2/min" }), () => ticks.shift()!);
    const c = ctx("m", { ip: "5.5.5.5" });
    guard.check(c);
    guard.check(c);
    guard.check(c); // window expired → allowed, no throw
  });

  it("is not bypassed by rotating the context on the same IP", async () => {
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "2/min" }), () => 0);
    // Same IP, a DIFFERENT (attacker-rotatable) contextId each call — must
    // still be limited, because the bucket is keyed on IP, not contextId.
    guard.check(ctx("m", { ip: "7.7.7.7", ctx: { contextId: "ctx0", taskId: "" }, requestId: "r" }));
    guard.check(ctx("m", { ip: "7.7.7.7", ctx: { contextId: "ctx1", taskId: "" }, requestId: "r" }));
    await expectReject(() =>
      guard.check(ctx("m", { ip: "7.7.7.7", ctx: { contextId: "ctxN", taskId: "" }, requestId: "r" })),
    );
  });

  it("bounds the key space (LRU past maxKeys)", () => {
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "100/min" }), () => 0, 4);
    for (let i = 0; i < 50; i++) {
      guard.check(ctx("m", { ip: `10.0.0.${i}` }));
    }
    expect(guard.bucketCount).toBeLessThanOrEqual(4);
  });
});

// --- Gjallar's own rate buckets ----------------------------------------------

/** The bucket a refused call names, or a failure when nothing was refused. */
async function bucketOf(call: () => unknown): Promise<string> {
  const e = await expectReject(call);
  expect(e).toBeInstanceOf(RateLimited);
  return (e as RateLimited).bucket;
}

describe("RateLimitGuard buckets", () => {
  it("names the buckets the vector pins", () => {
    const outcomes = JSON.parse(
      readFileSync(new URL("../../tests/vectors/agent_outcomes.json", import.meta.url), "utf-8"),
    ) as { rate_buckets: string[] };
    expect([IP_BUCKET, GJALLAR_TASK_BUCKET, GJALLAR_EVAL_BUCKET]).toEqual(outcomes.rate_buckets);
  });

  it("names the bucket it charged on every 429", async () => {
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "1/min" }), () => 0);
    const c = ctx("m", { ip: "9.9.9.9" });
    for (const [bucket, key] of [
      [IP_BUCKET, "ip:9.9.9.9"],
      [GJALLAR_TASK_BUCKET, "gjallar:task"],
      [GJALLAR_EVAL_BUCKET, "gjallar:eval"],
    ] as const) {
      guard.check(c, bucket);
      const e = (await expectReject(() => guard.check(c, bucket))) as RateLimited;
      expect(e).toBeInstanceOf(RateLimited);
      expect(e.bucket).toBe(bucket);
      expect([e.httpStatus, e.rpcCode]).toEqual([429, -32003]);
      expect(e.what).toBe(`more than 1 calls per 60s from ${key}`);
    }
  });

  it("charges a call with no bucket named to its IP", async () => {
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "1/min" }), () => 0);
    guard.check(ctx("m", { ip: "9.9.9.9" }));
    expect(await bucketOf(() => guard.check(ctx("m", { ip: "9.9.9.9" }), IP_BUCKET))).toBe(IP_BUCKET);
    guard.check(ctx("m", { ip: "8.8.8.8" })); // another IP's bucket is its own
  });

  it("leaves Gjallar's buckets open through an unsigned flood", async () => {
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "2/min" }), () => 0);
    const flood = ctx("m", { ip: "6.6.6.6" });
    guard.check(flood);
    guard.check(flood);
    await bucketOf(() => guard.check(flood));
    // Gjallar calls from the very same address still get their own budget.
    for (const bucket of [GJALLAR_TASK_BUCKET, GJALLAR_EVAL_BUCKET]) {
      guard.check(flood, bucket);
      guard.check(flood, bucket);
    }
  });

  it("keeps the eval and task buckets independent", async () => {
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "1/min" }), () => 0);
    guard.check(ctx("m"), GJALLAR_TASK_BUCKET);
    await bucketOf(() => guard.check(ctx("m"), GJALLAR_TASK_BUCKET));
    guard.check(ctx("m"), GJALLAR_EVAL_BUCKET);
    await bucketOf(() => guard.check(ctx("m"), GJALLAR_EVAL_BUCKET));
    guard.check(ctx("m")); // and neither touched the caller's IP bucket
  });

  it("runs Gjallar's buckets on the same window", async () => {
    const ticks = [0, 30, 61];
    const guard = new RateLimitGuard(new HarnessConfig({ rateLimit: "1/min" }), () => ticks.shift()!);
    guard.check(ctx("m"), GJALLAR_TASK_BUCKET);
    await bucketOf(() => guard.check(ctx("m"), GJALLAR_TASK_BUCKET));
    guard.check(ctx("m"), GJALLAR_TASK_BUCKET); // the first call left the window
  });
});

// --- Task 11: input / output -------------------------------------------------

describe("InputGuard / OutputGuard", () => {
  it("input guard runs validators in order", () => {
    const guard = new InputGuard(
      new HarnessConfig({ inputValidators: [(s) => s.trim().toUpperCase()] }),
    );
    expect(guard.apply(ctx("  hi "))).toBe("HI");
  });

  it("output guard filters then caps", () => {
    const guard = new OutputGuard(
      new HarnessConfig({ maxOutputBytes: 5, outputFilters: [(s) => s.replace(/x/g, "y")] }),
    );
    expect(guard.apply("xxxxxxxxxx")).toBe("yyyyy"); // filtered then truncated to 5 bytes
  });

  it("passes through with no cap", () => {
    const guard = new OutputGuard(new HarnessConfig({ maxOutputBytes: null }));
    expect(guard.apply("a".repeat(1000))).toBe("a".repeat(1000));
  });

  it("drops a partial multi-byte char at the cap like Python errors='ignore'", () => {
    // "aあ" = 0x61 0xe3 0x81 0x82; cap 3 cuts あ in half → Python drops it → "a"
    const guard = new OutputGuard(new HarnessConfig({ maxOutputBytes: 3 }));
    expect(guard.apply("aあ")).toBe("a");
  });
});

// --- No self-exemption: the agent's refusals and blank replies ----------------

const BLANK = JSON.parse(
  readFileSync(new URL("../../tests/vectors/blank_replies.json", import.meta.url), "utf-8"),
) as {
  blank_code_points: string[];
  blank_characters: string;
  blank: [string, string][];
  not_blank: [string, string][];
  after_cap: { reply: string; max_output_bytes: number; blank: boolean; why: string }[];
};

describe("the agent's refusals and blank replies", () => {
  it("are not guard rejections", () => {
    // A subclass would leave by HarnessReject's branch, with the author's status.
    const refusal = new AgentRefusal({ reason: "r", what: "w", why: "y", fix: "f", requestId: "q" });
    expect(refusal).not.toBeInstanceOf(HarnessReject);
    expect(new EmptyReply()).not.toBeInstanceOf(HarnessReject);
    expect(EmptyReply.name).toBe(EMPTY_REPLY_CLASS);
    expect(EMPTY_REPLY_CLASS).toBe("EmptyReply");
    expect(AGENT_REFUSAL_RPC_CODE).toBe(-32000);
  });

  it("judges blankness by the pinned set, Python's whitespace", () => {
    const pinned = BLANK.blank_code_points
      .map((point) => String.fromCodePoint(Number.parseInt(point.slice(2), 16)))
      .join("");
    expect(pinned).toBe(BLANK.blank_characters);
    expect(BLANK_CHARACTERS).toBe(pinned);
  });

  it.each(BLANK.blank)("refuses a blank reply after the filters: %j (%s)", (reply) => {
    expect(() => new OutputGuard(new HarnessConfig()).apply(reply)).toThrow(EmptyReply);
  });

  it.each(BLANK.not_blank)("passes a reply with anything else: %j (%s)", (reply) => {
    expect(new OutputGuard(new HarnessConfig()).apply(reply)).toBe(reply);
  });

  it.each(BLANK.after_cap)("judges blankness on what the cap leaves: $why", (c) => {
    const guard = new OutputGuard(new HarnessConfig({ maxOutputBytes: c.max_output_bytes }));
    if (c.blank) {
      expect(() => guard.apply(c.reply)).toThrow(EmptyReply);
    } else {
      expect(guard.apply(c.reply).trim()).not.toBe("");
    }
  });

  it("refuses a filter that blanks the reply", () => {
    const guard = new OutputGuard(new HarnessConfig({ outputFilters: [() => "\u3000"] }));
    expect(() => guard.apply("ok")).toThrow(EmptyReply);
  });
});

// --- A lone surrogate is not a reply the wire can carry -----------------------

const SURROGATES = JSON.parse(
  readFileSync(new URL("../../tests/vectors/lone_surrogates.json", import.meta.url), "utf-8"),
) as {
  replies: { why: string; reply: string; max_output_bytes: number | null; expect: string }[];
  messages: { why: string; message: string; max_message_bytes: number; refused: boolean }[];
};

describe("a lone surrogate", () => {
  it.each(SURROGATES.replies)("in a reply becomes the replacement character: $why", (c) => {
    const guard = new OutputGuard(new HarnessConfig({ maxOutputBytes: c.max_output_bytes }));
    expect(guard.apply(c.reply)).toBe(c.expect);
  });

  it.each(SURROGATES.messages)("in a message counts as the replacement character: $why", (c) => {
    const guard = new SizeLimitGuard(new HarnessConfig({ maxMessageBytes: c.max_message_bytes }));
    const ctx = { message: c.message, agentContext: null, clientIp: "1.2.3.4", gjallarMeta: {}, requestId: "r1" };
    if (c.refused) expect(() => guard.check(ctx)).toThrow(HarnessReject);
    else expect(() => guard.check(ctx)).not.toThrow();
  });
});

// --- Red-team fixes: bounded nonce cache -------------------------------------

describe("NonceCache", () => {
  it("evicts after the TTL", () => {
    const ticks = [0, 0, 400];
    const cache = new NonceCache({ ttlS: 300, clock: () => ticks.shift()! });
    cache.add("n1"); // t=0
    expect(cache.has("n1")).toBe(true); // t=0 → present
    expect(cache.has("n1")).toBe(false); // t=400 > ttl → evicted
  });

  it("bounds memory via maxSize", () => {
    const cache = new NonceCache({ ttlS: 10_000, maxSize: 3, clock: () => 0 });
    for (let i = 0; i < 10; i++) cache.add(`n${i}`);
    expect(cache.size).toBe(3);
  });

  it("addIfAbsent is the atomic check-and-record step", () => {
    const cache = new NonceCache({ ttlS: 300 });
    expect(cache.addIfAbsent("n-1")).toBe(true);
    expect(cache.addIfAbsent("n-1")).toBe(false); // replay
    expect(cache.has("n-1")).toBe(true);
  });

  it("survives heavy interleaved add/has with aggressive eviction", () => {
    // Python's threaded hammer test guards a mutex; Node is single-threaded,
    // so this exercises the same evict-while-mutating paths sequentially.
    const cache = new NonceCache({ ttlS: 1, maxSize: 8 });
    for (let worker = 0; worker < 8; worker++) {
      for (let i = 0; i < 500; i++) {
        cache.addIfAbsent(`w${worker}-n${i}`);
        cache.has(`w${worker}-n${i}`);
      }
    }
  });
});

// --- Config validation: fail at construction, not first request --------------

describe("HarnessConfig validation", () => {
  it("'10/day' means 10 per DAY (86400s window)", () => {
    // The old Python parser silently fell back to a 60s window for unknown
    // units, making the limit 1440x more permissive.
    expect(parseRate("10/day")).toEqual([10, 86400]);
  });

  it("rejects an unknown unit at config time", () => {
    expect(() => new HarnessConfig({ rateLimit: "10/fortnight" })).toThrow(/rate_limit/);
  });

  it("rejects a malformed spec at config time", () => {
    // A typo'd spec used to pass serve() startup and then 500 EVERY request
    // from inside the lazily-built pipeline, never mentioning rate_limit.
    expect(() => new HarnessConfig({ rateLimit: "60 per min" })).toThrow(/rate_limit/);
  });

  it("rejects a non-positive count at config time", () => {
    expect(() => new HarnessConfig({ rateLimit: "0/min" })).toThrow(/rate_limit/);
    expect(() => new HarnessConfig({ rateLimit: "x/min" })).toThrow(/not an integer count/);
  });

  it("rejects Object.prototype names as units (no prototype-chain fall-through)", () => {
    // A bare bracket lookup would let 'constructor'/'toString'/'__proto__'
    // bind windowSeconds to an inherited function, silently corrupting the
    // rate limiter (window comparisons become NaN → nothing ever evicts).
    // Python's `unit not in _RATE_UNIT_SECONDS` has no such chain.
    for (const unit of ["constructor", "toString", "valueOf", "hasOwnProperty", "__proto__"]) {
      expect(() => parseRate(`10/${unit}`)).toThrow(/rate_limit/);
      expect(() => new HarnessConfig({ rateLimit: `10/${unit}` })).toThrow(/rate_limit/);
    }
  });

  it("rejects a scheme-less publicUrl at config time", () => {
    // A scheme-less public_url flips auto→strict while deriving an EMPTY
    // agentDid, so strict rejects every legitimate proof (silent self-DoS).
    expect(() => new HarnessConfig({ publicUrl: "bella-italia.fly.dev" })).toThrow(/public_url/);
  });

  it("accepts an absolute http(s) publicUrl", () => {
    const cfg = new HarnessConfig({ publicUrl: "https://bella-italia.fly.dev" });
    expect(cfg.publicUrl).toBe("https://bella-italia.fly.dev");
  });

  it("has the pinned secure defaults", () => {
    const cfg = new HarnessConfig();
    expect(cfg.maxBodyBytes).toBe(1_048_576);
    expect(cfg.maxMessageBytes).toBe(262_144);
    expect(cfg.rateLimit).toBe("60/min");
    expect(cfg.signatureMode).toBe("auto");
    expect(cfg.issuerDid).toBe("did:web:gjallarai.com");
    expect(cfg.inputValidators).toEqual([]);
    expect(cfg.outputFilters).toEqual([]);
    expect(cfg.maxOutputBytes).toBe(65_536);
    expect(cfg.nonceCacheTtlS).toBe(300);
    expect(cfg.publicUrl).toBeNull();
    expect(cfg.autoRecall).toBe(true);
  });
});

// --- Task 16 + red-team fixes: SignatureGate mode rules ----------------------

function goldenResolver(): () => Promise<Buffer> {
  return async () => extractEd25519KeyFromDid(VEC.did_document);
}

/** A strict agent that trusts the golden vector's issuer, which its proof
 * names in verificationMethod (`did:web:gjallar.io`). */
function goldenStrictConfig(init: Record<string, unknown> = {}): HarnessConfig {
  return new HarnessConfig({
    signatureMode: "strict",
    publicUrl: "https://bella.example.com",
    issuerDid: VEC.did_document["id"] as string,
    ...init,
  });
}

function gateCtx(
  message: string,
  opts: { meta?: Record<string, unknown>; taskId?: string } = {},
): GuardContext {
  return ctx(message, {
    meta: opts.meta ?? {},
    ctx: { contextId: "ctx-1", taskId: opts.taskId ?? "" },
  });
}

describe("SignatureGate", () => {
  it("strict mode rejects an unsigned call with missing_proof", async () => {
    const gate = new SignatureGate(
      new HarnessConfig({ signatureMode: "strict", publicUrl: "https://bella.example.com" }),
      null,
      { resolveIssuerKey: goldenResolver() },
    );
    const e = await expectReject(gate.check(gateCtx("hi")));
    expect(e.httpStatus).toBe(401);
    expect(e.reason).toBe("missing_proof");
  });

  it("open mode allows unsigned calls", async () => {
    const gate = new SignatureGate(new HarnessConfig({ signatureMode: "open" }));
    await gate.check(gateCtx("hi")); // no throw
  });

  it("strict mode accepts the valid signed golden call", async () => {
    const gate = new SignatureGate(
      goldenStrictConfig(),
      null,
      { resolveIssuerKey: goldenResolver() },
    );
    await gate.check(
      gateCtx(VEC.message, {
        meta: { invocationProof: VEC.invocationProof },
        taskId: VEC.task_id,
      }),
    ); // no throw
  });

  it("strict mode rejects a tampered message", async () => {
    const gate = new SignatureGate(
      goldenStrictConfig(),
      null,
      { resolveIssuerKey: goldenResolver() },
    );
    const e = await expectReject(
      gate.check(
        gateCtx("TAMPERED — not the signed message", {
          meta: { invocationProof: VEC.invocationProof },
          taskId: VEC.task_id,
        }),
      ),
    );
    expect(e.httpStatus).toBe(401);
    expect(e.reason).toContain("messageHash");
  });

  it("auto + publicUrl set → strict, regardless of the caller's IP", async () => {
    // The proxy-safe fix: behind a same-host proxy the caller IP is 127.0.0.1,
    // which previously fooled auto into warn.
    const gate = new SignatureGate(
      new HarnessConfig({ signatureMode: "auto", publicUrl: "https://bella.example.com" }),
      null,
      { resolveIssuerKey: goldenResolver() },
    );
    const e = await expectReject(gate.check(gateCtx("hi")));
    expect(e.httpStatus).toBe(401);
    expect(e.reason).toBe("missing_proof");
  });

  it("auto without publicUrl → warn: allows, and warns exactly once", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const gate = new SignatureGate(new HarnessConfig()); // auto default, no publicUrl
    await gate.check(gateCtx("hi")); // no throw
    await gate.check(gateCtx("hi again"));
    const unenforced = warn.mock.calls.filter((c) => String(c[0]).includes("NOT enforced"));
    expect(unenforced).toHaveLength(1); // one-time config warning
  });

  it("strict without publicUrl is a loud config error", async () => {
    const gate = new SignatureGate(new HarnessConfig({ signatureMode: "strict" }));
    const e = await expectReject(gate.check(gateCtx("hi")));
    expect(e.httpStatus).toBe(500);
    expect(e.reason).toBe("public_url_required");
  });

  it("fails closed with issuer_unresolved when the key fetch fails", async () => {
    const gate = new SignatureGate(
      goldenStrictConfig(),
      null,
      {
        resolveIssuerKey: async () => {
          throw new Error("dns is down");
        },
      },
    );
    const e = await expectReject(
      gate.check(gateCtx("hi", { meta: { invocationProof: VEC.invocationProof } })),
    );
    expect(e.httpStatus).toBe(401);
    expect(e.reason).toBe("issuer_unresolved");
    expect(e.what).toContain("dns is down");
  });

  it("rejects a replayed proof through the gate's own NonceCache", async () => {
    const gate = new SignatureGate(
      goldenStrictConfig(),
      null,
      { resolveIssuerKey: goldenResolver() },
    );
    const good = () =>
      gateCtx(VEC.message, {
        meta: { invocationProof: VEC.invocationProof },
        taskId: VEC.task_id,
      });
    await gate.check(good()); // first use passes
    const e = await expectReject(gate.check(good()));
    expect(e.reason).toContain("replay");
  });

  it("warn mode logs and allows an invalid proof", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const gate = new SignatureGate(new HarnessConfig({ signatureMode: "warn" }), null, {
      resolveIssuerKey: goldenResolver(),
    });
    await gate.check(gateCtx("hi")); // missing proof → warned, allowed
    expect(
      warn.mock.calls.some((c) => String(c[0]).includes("signature missing_proof (allowed in warn mode)")),
    ).toBe(true);
  });
});

/**
 * A 1.0 first send carries no taskId, so the network's proof binds the message's
 * messageId instead (design R5). The gate has to be handed the call's messageId
 * for that binding to be checkable at all.
 */
describe("SignatureGate — a 1.0 proof bound by messageId", () => {
  const PUBLIC_URL = "https://bella.example.com";
  const AGENT_DID = "did:web:bella.example.com";

  function signed1_0(message: string, messageId: string) {
    const { publicKey, privateKey } = generateKeyPairSync("ed25519");
    const der = publicKey.export({ format: "der", type: "spki" });
    const rawPub = Buffer.from(der.subarray(der.length - 32));
    const claims = { nonce: randomUUID(), messageId, agentDid: AGENT_DID, messageHash: hashContent(message) };
    const proofValue = Buffer.from(cryptoSign(null, jcsCanonical(claims), privateKey)).toString("base64url");
    return { proof: { claims, proofValue }, resolver: async () => rawPub };
  }

  const strictGate = (resolver: () => Promise<Buffer>) =>
    new SignatureGate(new HarnessConfig({ signatureMode: "strict", publicUrl: PUBLIC_URL }), null, {
      resolveIssuerKey: resolver,
    });

  /** The call's messageId rides on its context, as Python's `ctx.message_id`. */
  const callCtx = (proof: unknown, messageId?: string): GuardContext =>
    ctx("hi", {
      meta: { invocationProof: proof },
      ctx: { contextId: "ctx-1", taskId: randomUUID(), ...(messageId !== undefined ? { messageId } : {}) },
    });

  it("accepts it when the messageId is this call's", async () => {
    const { proof, resolver } = signed1_0("hi", "m-1");
    await strictGate(resolver).check(callCtx(proof, "m-1")); // no throw
  });

  it("rejects it when the messageId is another call's", async () => {
    const { proof, resolver } = signed1_0("hi", "m-1");
    const e = await expectReject(strictGate(resolver).check(callCtx(proof, "m-2")));
    expect(e.httpStatus).toBe(401);
    expect(e.reason).toBe("messageId mismatch");
  });

  it("rejects it when the call carries no messageId at all", async () => {
    const { proof, resolver } = signed1_0("hi", "m-1");
    const e = await expectReject(strictGate(resolver).check(callCtx(proof)));
    expect(e.reason).toBe("messageId mismatch");
  });

  it("verifies it through the composed pipeline", async () => {
    const { proof, resolver } = signed1_0("hi", "m-1");
    const cfg = new HarnessConfig({ signatureMode: "strict", publicUrl: PUBLIC_URL, autoRecall: false });
    const pipeline = composePipeline(echoAgent(), cfg, { resolveIssuerKey: resolver });
    const args = runArgs("hi", {
      gjallarMeta: { invocationProof: proof },
      ctx: { contextId: "ctx-1", taskId: randomUUID(), messageId: "m-1" },
    });
    expect(await pipeline.run(args)).toBe("invoke:hi");
  });
});

// --- composePipeline ---------------------------------------------------------

function echoAgent(overrides: Partial<PipelineAgent> = {}): PipelineAgent {
  return {
    handleInvoke: (message: string) => `invoke:${message}`,
    handleEvalInvoke: (message: string) => `eval:${message}`,
    ...overrides,
  };
}

function runArgs(message: string, over: Record<string, unknown> = {}) {
  return {
    message,
    ctx: { contextId: "ctx-1", taskId: "t-1" },
    clientIp: "1.2.3.4",
    gjallarMeta: {},
    requestId: "r1",
    isEval: false,
    ...over,
  };
}

describe("composePipeline", () => {
  const openCfg = (init: Record<string, unknown> = {}) =>
    new HarnessConfig({ signatureMode: "open", autoRecall: false, ...init });

  it("runs Size → Rate → Signature → Input → handler → Output", async () => {
    const cfg = openCfg({
      inputValidators: [(s: string) => s.trim()],
      outputFilters: [(s: string) => s.toUpperCase()],
    });
    const pipeline = composePipeline(echoAgent(), cfg);
    expect(await pipeline.run(runArgs("  hello  "))).toBe("INVOKE:HELLO");
  });

  it("rejects an oversized message before the handler runs", async () => {
    let handlerRan = false;
    const pipeline = composePipeline(
      echoAgent({
        handleInvoke: (m: string) => {
          handlerRan = true;
          return m;
        },
      }),
      openCfg({ maxMessageBytes: 4 }),
    );
    const e = await expectReject(pipeline.run(runArgs("toolong")));
    expect(e.reason).toBe("message_too_large");
    expect(handlerRan).toBe(false);
  });

  it("dispatches eval to handleEvalInvoke only when an evalHandler exists", async () => {
    const withEval = composePipeline(echoAgent({ evalHandler: () => "x" }), openCfg());
    expect(await withEval.run(runArgs("q", { isEval: true }))).toBe("eval:q");
    const withoutEval = composePipeline(echoAgent(), openCfg());
    expect(await withoutEval.run(runArgs("q", { isEval: true }))).toBe("invoke:q");
  });

  it("skipCheapGuards avoids double-billing the rate limiter", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const pipeline = composePipeline(echoAgent(), openCfg({ rateLimit: "1/min" }));
    await pipeline.run(runArgs("a")); // bills the single budget slot
    // A caller that already ran checkCheap inline passes skipCheapGuards —
    // the rate guard must not count the same request twice.
    expect(await pipeline.run(runArgs("b", { skipCheapGuards: true }))).toBe("invoke:b");
    const e = await expectReject(pipeline.run(runArgs("c")));
    expect(e.reason).toBe("rate_limited");
  });

  it("checkCheap enforces size + rate without touching the handler", async () => {
    const pipeline = composePipeline(echoAgent(), openCfg({ maxMessageBytes: 4 }));
    // Called without `!`, as before admit existed: checkCheap stays required
    // on composePipeline's result (checked by tsc, not vitest).
    const e = await expectReject(() => pipeline.checkCheap(runArgs("toolong")));
    expect(e.reason).toBe("message_too_large");
  });

  it("skipCheapGuards still verifies the proof, and warns once that it is deprecated", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const pipeline = composePipeline(echoAgent(), goldenStrictConfig({ autoRecall: false }), {
      resolveIssuerKey: goldenResolver(),
    });
    for (const message of ["a", "b"]) {
      const e = await expectReject(pipeline.run(runArgs(message, { skipCheapGuards: true })));
      expect(e.reason).toBe("missing_proof");
    }
    const deprecations = warn.mock.calls.filter((c) => String(c[0]).includes("skipCheapGuards"));
    expect(deprecations).toHaveLength(1);
    expect(String(deprecations[0]![0])).toContain("admit");
  });

  it("propagates handler exceptions unswallowed (server sanitizes them)", async () => {
    const pipeline = composePipeline(
      echoAgent({
        handleInvoke: () => {
          throw new Error("handler blew up");
        },
      }),
      openCfg(),
    );
    await expect(pipeline.run(runArgs("m"))).rejects.toThrow("handler blew up");
  });

  it("verifies the golden proof end-to-end in strict mode", async () => {
    const cfg = goldenStrictConfig({ autoRecall: false });
    const pipeline = composePipeline(echoAgent(), cfg, { resolveIssuerKey: goldenResolver() });
    const signed = runArgs(VEC.message, {
      ctx: { contextId: "ctx-1", taskId: VEC.task_id },
      gjallarMeta: { invocationProof: VEC.invocationProof },
    });
    expect(await pipeline.run(signed)).toBe(`invoke:${VEC.message}`);
    const e = await expectReject(pipeline.run(runArgs("unsigned")));
    expect(e.reason).toBe("missing_proof");
  });

  it.skipIf(!HISTORY_LANDED)(
    "auto-recall outside a callback context injects nothing (best-effort)",
    async () => {
      const cfg = new HarnessConfig({ signatureMode: "open", autoRecall: true });
      const pipeline = composePipeline(echoAgent(), cfg);
      // No network-granted callback in scope → recallContext returns "" and
      // the message reaches the handler unchanged.
      expect(await pipeline.run(runArgs("hello"))).toBe("invoke:hello");
    },
  );
});

// --- The proof's shape, checked before any I/O --------------------------------
//
// checkShape is what admission runs before verifying anything: a proof that
// could never verify for this agent is refused there, through the same mode
// rule and the same 401 text as check() (Python: test_signature_verify.py).

const SHAPE_PUBLIC_URL = "https://agent.example.com";
const SHAPE_AGENT_DID = "did:web:agent.example.com";
const SHAPE_ISSUER = "did:web:shape.example.com";

function seededKey(first: number): KeyObject {
  const seed = Buffer.from(Array.from({ length: 32 }, (_v, i) => first + i));
  return createPrivateKey({
    key: Buffer.concat([Buffer.from("302e020100300506032b657004220420", "hex"), seed]),
    format: "der",
    type: "pkcs8",
  });
}

function rawPublicKey(privateKey: KeyObject): Buffer {
  const der = createPublicKey(privateKey).export({ format: "der", type: "spki" });
  return Buffer.from(der.subarray(der.length - 32));
}

const GJALLAR_KEY = seededKey(0);
const FORGER_KEY = seededKey(1);

function signedProof(
  message: string,
  messageId: string,
  opts: { key?: KeyObject; agentDid?: string; issuer?: string } = {},
): Record<string, unknown> {
  const claims = {
    nonce: randomUUID(),
    messageId,
    agentDid: opts.agentDid ?? SHAPE_AGENT_DID,
    messageHash: hashContent(message),
  };
  const proofValue = Buffer.from(
    cryptoSign(null, jcsCanonical(claims), opts.key ?? GJALLAR_KEY),
  ).toString("base64url");
  return { verificationMethod: `${opts.issuer ?? SHAPE_ISSUER}#key-1`, claims, proofValue };
}

const shapeGate = (mode: SignatureMode, resolver: IssuerResolver = noKeys) =>
  new SignatureGate(
    new HarnessConfig({ signatureMode: mode, publicUrl: SHAPE_PUBLIC_URL, issuerDid: SHAPE_ISSUER }),
    null,
    { resolveIssuerKey: resolver },
  );

type IssuerResolver = () => Promise<Buffer>;

const noKeys: IssuerResolver = async () => {
  throw new Error("the shape check must do no I/O");
};

const shapeCtx = (proof: unknown, messageId = "m-1"): GuardContext =>
  ctx("hi", {
    meta: proof === undefined ? {} : { invocationProof: proof },
    ctx: { contextId: "ctx-1", taskId: "t-1", messageId },
  });

const shaped = (changes: Record<string, unknown> = {}): Record<string, unknown> => ({
  ...signedProof("hi", "m-1"),
  ...changes,
});

const withClaims = (claims: Record<string, unknown>): Record<string, unknown> => {
  const proof = shaped();
  return { ...proof, claims: { ...(proof["claims"] as Record<string, unknown>), ...claims } };
};

const withoutKey = (o: Record<string, unknown>, key: string): Record<string, unknown> =>
  Object.fromEntries(Object.entries(o).filter(([k]) => k !== key));

const BAD_SHAPES: [string, unknown, string][] = [
  ["a proof that is not an object", "junk", "malformed proof"],
  ["claims that are not an object", shaped({ claims: "junk" }), "malformed proof"],
  ["no proofValue", withoutKey(shaped(), "proofValue"), "malformed proof"],
  ["a proofValue that is not a string", shaped({ proofValue: { v: "x" } }), "malformed proof"],
  ["another agent's DID", withClaims({ agentDid: "did:web:other-agent.example.com" }), "agentDid mismatch"],
  [
    "no agent DID",
    { ...shaped(), claims: withoutKey(shaped()["claims"] as Record<string, unknown>, "agentDid") },
    "agentDid mismatch",
  ],
  ["another issuer", shaped({ verificationMethod: "did:web:other-issuer.example.com#key-1" }), "issuer mismatch"],
  [
    "an issuer that only starts like ours",
    shaped({ verificationMethod: `${SHAPE_ISSUER}.evil.example.com#key-1` }),
    "issuer mismatch",
  ],
  [
    "a verificationMethod that is not a string",
    shaped({ verificationMethod: { id: `${SHAPE_ISSUER}#key-1` } }),
    "issuer mismatch",
  ],
];

describe("SignatureGate.checkShape", () => {
  it("passes a well-formed proof without any I/O", () => {
    const gate = shapeGate("strict");
    expect(gate.checkShape(shapeCtx(shaped()))).toBe(true);
    // Gjallar has always named its issuer; a proof that names none is left to check().
    expect(gate.checkShape(shapeCtx(withoutKey(shaped(), "verificationMethod")))).toBe(true);
    expect(gate.checkShape(shapeCtx(shaped({ verificationMethod: SHAPE_ISSUER })))).toBe(true);
  });

  it.each(BAD_SHAPES)("refuses a strict proof with %s", async (_label, proof, reason) => {
    const e = await expectReject(() => shapeGate("strict").checkShape(shapeCtx(proof)));
    expect([e.httpStatus, e.rpcCode, e.reason]).toEqual([401, -32001, reason]);
    expect(e.what).toBe(`invocationProof rejected: ${reason}`);
    expect(e.requestId).toBe("r1");
  });

  it.each(BAD_SHAPES)("lets warn mode through unverified with %s", (_label, proof, reason) => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(shapeGate("warn").checkShape(shapeCtx(proof))).toBe(false);
    expect(
      warn.mock.calls.some((c) => String(c[0]).includes(`signature ${reason} (allowed in warn mode) req=r1`)),
    ).toBe(true);
  });

  // Python's `not proof`: an empty object or array is no proof, as in pip.
  it.each([[undefined], [null], [""], [{}], [[]]])("refuses a missing proof (%j) by the mode", async (proof) => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const e = await expectReject(() => shapeGate("strict").checkShape(shapeCtx(proof)));
    expect([e.httpStatus, e.reason, e.what]).toEqual([401, "missing_proof", "request carried no invocationProof"]);
    expect(shapeGate("warn").checkShape(shapeCtx(proof))).toBe(false);
    expect(
      warn.mock.calls.some((c) => String(c[0]).includes("signature missing_proof (allowed in warn mode) req=r1")),
    ).toBe(true);
  });

  it("has nothing to verify in open mode", () => {
    expect(shapeGate("open").checkShape(shapeCtx("junk"))).toBe(false);
    expect(shapeGate("open").checkShape(shapeCtx(shaped()))).toBe(false);
  });

  it("names a strict agent with no publicUrl", async () => {
    const gate = new SignatureGate(new HarnessConfig({ signatureMode: "strict", issuerDid: SHAPE_ISSUER }));
    const e = await expectReject(() => gate.checkShape(shapeCtx(shaped())));
    expect([e.httpStatus, e.reason]).toEqual([500, "public_url_required"]);
  });

  it("is applied by check(), so the gate on its own decides as admission does", async () => {
    const gate = shapeGate("strict", async () => rawPublicKey(GJALLAR_KEY));
    expect(await gate.check(shapeCtx(shaped()))).toBe(true);
    const e = await expectReject(
      gate.check(shapeCtx(shaped({ verificationMethod: "did:web:other.example.com#key-1" }))),
    );
    expect(e.reason).toBe("issuer mismatch");
  });

  it("reads as any other proof refusal: one definition of the 401 text", async () => {
    const gate = shapeGate("strict", async () => rawPublicKey(GJALLAR_KEY));
    const shape = await expectReject(() =>
      gate.checkShape(shapeCtx(shaped({ verificationMethod: "did:web:other.example.com" }))),
    );
    const full = await expectReject(gate.check(shapeCtx(signedProof("hi", "m-1", { key: FORGER_KEY }))));
    expect(full.reason).toBe("invalid_signature");
    for (const refusal of [shape, full]) {
      expect(refusal.what).toBe(`invocationProof rejected: ${refusal.reason}`);
    }
    expect(shape.why).toBe(full.why);
    expect(shape.fix).toBe(full.fix);
  });
});

// --- Admission: Size, Rate(unsigned), Signature, Rate(signed) ----------------

describe("composePipeline admission", () => {
  let seq = 0;

  const admitting = (init: Record<string, unknown>, resolver?: IssuerResolver) =>
    composePipeline(
      echoAgent(),
      new HarnessConfig({
        publicUrl: SHAPE_PUBLIC_URL,
        issuerDid: SHAPE_ISSUER,
        autoRecall: false,
        taskHealth: null,
        ...init,
      }),
      { resolveIssuerKey: resolver ?? (async () => rawPublicKey(GJALLAR_KEY)) },
    );

  type ProofOf = (message: string, messageId: string) => Record<string, unknown>;

  /** One call; `proof` is built for the message and a fresh messageId. */
  const call = (opts: { proof?: ProofOf; isEval?: boolean; message?: string } = {}) => {
    const message = opts.message ?? "Book a table";
    const messageId = `m-${(seq += 1)}`;
    return {
      message,
      ctx: { contextId: "c-1", taskId: "t-1", messageId },
      clientIp: "1.2.3.4",
      gjallarMeta: opts.proof ? { invocationProof: opts.proof(message, messageId) } : {},
      requestId: "r-1",
      isEval: opts.isEval ?? false,
    };
  };

  const valid: ProofOf = (m, id) => signedProof(m, id);
  const forged: ProofOf = (m, id) => signedProof(m, id, { key: FORGER_KEY });

  it("charges a verified call to its kind's bucket", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const p = admitting({ signatureMode: "warn", rateLimit: "1/min" });
    expect(await p.admit!(call({ proof: valid }))).toBe(true);
    expect(await bucketOf(() => p.admit!(call({ proof: valid })))).toBe(GJALLAR_TASK_BUCKET);
    expect(await p.admit!(call({ proof: valid, isEval: true }))).toBe(true);
    expect(await bucketOf(() => p.admit!(call({ proof: valid, isEval: true })))).toBe(GJALLAR_EVAL_BUCKET);
    // None of that touched the caller's own address.
    expect(await p.admit!(call())).toBe(false);
    expect(await bucketOf(() => p.admit!(call()))).toBe(IP_BUCKET);
  });

  it("charges a proof that does not verify to the IP bucket before its 401", async () => {
    const p = admitting({ rateLimit: "2/min" });
    for (let i = 0; i < 2; i += 1) {
      const e = await expectReject(p.admit!(call({ proof: forged })));
      expect([e.httpStatus, e.reason]).toEqual([401, "invalid_signature"]);
    }
    expect(await bucketOf(() => p.admit!(call({ proof: forged })))).toBe(IP_BUCKET);
    expect(await p.admit!(call({ proof: valid }))).toBe(true); // Gjallar's stays open
  });

  it("charges warn mode's unverified proof to the IP bucket", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const p = admitting({ signatureMode: "warn", rateLimit: "1/min" });
    expect(await p.admit!(call({ proof: forged }))).toBe(false);
    expect(await bucketOf(() => p.admit!(call()))).toBe(IP_BUCKET);
  });

  it("charges every call to the IP bucket in open mode", async () => {
    const p = admitting({ signatureMode: "open", rateLimit: "1/min" });
    expect(await p.admit!(call({ proof: valid }))).toBe(false);
    expect(await bucketOf(() => p.admit!(call({ proof: valid })))).toBe(IP_BUCKET);
  });

  it("refuses a strict proof of the wrong shape without resolving any key", async () => {
    const p = admitting({ rateLimit: "2/min" }, noKeys);
    const otherAgent: ProofOf = (m, id) => signedProof(m, id, { agentDid: "did:web:other-agent.example.com" });
    for (const [proof, reason] of [
      [otherAgent, "agentDid mismatch"],
      [undefined, "missing_proof"],
    ] as const) {
      const e = await expectReject(p.admit!(call({ proof })));
      expect([e.httpStatus, e.reason]).toEqual([401, reason]);
    }
    // Both refusals were charged to the caller's IP first.
    expect(await bucketOf(() => p.admit!(call({ proof: otherAgent })))).toBe(IP_BUCKET);
  });

  it("checks the size first", async () => {
    const p = admitting({ maxMessageBytes: 4, rateLimit: "1/min" });
    const e = await expectReject(p.admit!(call({ proof: valid, message: "too long" })));
    expect(e.reason).toBe("message_too_large");
  });

  it("is run by run() itself when given no verdict, and only then", async () => {
    const p = admitting({ rateLimit: "1/min" });
    const e = await expectReject(p.run(call()));
    expect(e.reason).toBe("missing_proof");
    expect(await p.run(call({ proof: valid }))).toBe("invoke:Book a table");
    // Given the verdict, run admits nothing again: the bucket is not charged twice.
    expect(await p.run({ ...call({ proof: valid }), verified: true })).toBe("invoke:Book a table");
  });
});
