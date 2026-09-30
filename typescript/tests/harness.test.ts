/**
 * Harness guard tests: size, rate, input, output, the reject shape, config
 * validation, NonceCache, SignatureGate mode rules, and the composed
 * pipeline. Mirrors ../tests/test_harness_guards.py plus the gate-level
 * assertions of ../tests/test_signature_verify.py (Task 16 / red-team fixes),
 * exercised against SignatureGate/composePipeline directly instead of the
 * HTTP server (owned by another module).
 */

import { generateKeyPairSync, randomUUID, sign as cryptoSign } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GuardContext, HarnessConfig, AgentContextLike, parseRate } from "../src/harness/config.js";
import { HarnessReject } from "../src/harness/errors.js";
import { InputGuard, OutputGuard, RateLimitGuard, SizeLimitGuard } from "../src/harness/guards.js";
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
      new HarnessConfig({ signatureMode: "strict", publicUrl: "https://bella.example.com" }),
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
      new HarnessConfig({ signatureMode: "strict", publicUrl: "https://bella.example.com" }),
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
      new HarnessConfig({ signatureMode: "strict", publicUrl: "https://bella.example.com" }),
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
      new HarnessConfig({ signatureMode: "strict", publicUrl: "https://bella.example.com" }),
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
    const e = await expectReject(() => pipeline.checkCheap(runArgs("toolong")));
    expect(e.reason).toBe("message_too_large");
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
    const cfg = new HarnessConfig({
      signatureMode: "strict",
      publicUrl: "https://bella.example.com",
      autoRecall: false,
    });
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
