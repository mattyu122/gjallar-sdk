/**
 * `gjallar verify` — the signature-gate rung. One deliberately UNSIGNED
 * message/send: a rejection (401/403) is the PASS, a 200 is a WARN pointing at
 * GJALLAR_PUBLIC_URL, anything else is a FAIL. The other four rungs are locked
 * in cli.test.ts; this file covers the fifth and the probe it shares with
 * publish.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  SEND_TIMEOUT_MS,
  UNSIGNED_ACCEPTED_HINT,
  UNSIGNED_TIMED_OUT_HINT,
  cmdVerify,
  probeUnsignedSend,
  signatureGateVerdict,
  unsignedSendPayload,
} from "../src/commands/verify.js";

let stdoutLines: string[];

beforeEach(() => {
  stdoutLines = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    stdoutLines.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const stdout = (): string => stdoutLines.join("");

describe("signatureGateVerdict", () => {
  it.each([401, 403])("PASS on %s — a strict gate rejected the unsigned call", (status) => {
    expect(signatureGateVerdict(status, true)).toEqual([
      "PASS",
      "strict — unsigned calls rejected",
    ]);
  });

  it("WARN on 200 and names the env var that fixes it", () => {
    const [status, detail] = signatureGateVerdict(200, true);
    expect(status).toBe("WARN");
    expect(detail).toBe(UNSIGNED_ACCEPTED_HINT);
    expect(detail).toContain("GJALLAR_PUBLIC_URL");
  });

  it.each([404, 500, 302])("FAIL on any other status (%s)", (status) => {
    expect(signatureGateVerdict(status, true)).toEqual(["FAIL", `status ${status}`]);
  });

  it("FAIL when neither the probe nor the card fetch got an answer", () => {
    expect(signatureGateVerdict(null, false)).toEqual(["FAIL", "agent unreachable"]);
  });

  it("WARN when the probe got no answer but the card was fetched — a timeout, not an outage", () => {
    expect(signatureGateVerdict(null, true)).toEqual(["WARN", UNSIGNED_TIMED_OUT_HINT]);
  });
});

describe("probeUnsignedSend", () => {
  it("POSTs one message/send with no invocation proof and returns the status", async () => {
    const calls: Array<[string, Record<string, unknown>, number]> = [];
    const status = await probeUnsignedSend("https://a.example.com/", async (url, body, t) => {
      calls.push([url, body, t]);
      return { status: 403 };
    });
    expect(status).toBe(403);
    expect(calls).toHaveLength(1);
    const [url, body, timeout] = calls[0]!;
    expect(url).toBe("https://a.example.com/a2a");
    expect(body).toEqual(unsignedSendPayload());
    expect(body["method"]).toBe("message/send");
    expect(JSON.stringify(body)).not.toContain("invocationProof");
    // Same transport budget as the message/send rung: on a warn-mode agent the
    // unsigned call reaches the same brain, so a tighter budget here would fail
    // handlers rung 2 just passed.
    expect(timeout).toBe(SEND_TIMEOUT_MS);
    expect(SEND_TIMEOUT_MS).toBe(30_000);
  });

  it("uses ids distinct from the smoke probe so transcripts can tell them apart", () => {
    const payload = unsignedSendPayload();
    expect(payload["id"]).not.toBe("verify-msg");
    const message = (payload["params"] as Record<string, Record<string, unknown>>)["message"]!;
    expect(message["messageId"]).not.toBe("verify-1");
  });

  it("returns null instead of throwing when the agent is unreachable", async () => {
    const status = await probeUnsignedSend("https://a.example.com", async () => {
      throw new TypeError("fetch failed");
    });
    expect(status).toBeNull();
  });
});

// --- cmdVerify: the rung in place -------------------------------------------

/**
 * A healthy agent whose response to an UNSIGNED message/send is configurable.
 * `"timeout"` models a warn-mode agent whose brain outlasts the transport
 * budget: the smoke probe answers, the unsigned probe aborts the way
 * `AbortSignal.timeout` would.
 */
function agentStub(baseOrigin: string, unsignedStatus: number | "timeout"): typeof fetch {
  const card = { gjallar: "1.0", name: "Bella", endpoints: { invoke: `${baseOrigin}/a2a` } };
  return (async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/.well-known/gjallar.json")) {
      return new Response(JSON.stringify(card), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (url.endsWith("/a2a")) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      if (body["id"] === "verify-unsigned") {
        if (unsignedStatus === "timeout") {
          throw new DOMException("The operation was aborted due to timeout", "TimeoutError");
        }
        return new Response(JSON.stringify({ jsonrpc: "2.0", id: body["id"], error: {} }), {
          status: unsignedStatus,
          headers: { "content-type": "application/json" },
        });
      }
      if (body["method"] === "message/send") {
        return new Response(
          JSON.stringify({
            jsonrpc: "2.0",
            id: body["id"],
            result: { artifacts: [{ parts: [{ text: "hello", mediaType: "text/plain" }] }], taskId: "t" },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          jsonrpc: "2.0",
          id: body["id"],
          error: { code: -32601, message: "Method not found" },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    throw new Error(`unexpected fetch: ${url}`);
  }) as typeof fetch;
}

describe("cmdVerify — signature gate rung", () => {
  it("PASSes when the agent rejects the unsigned probe", async () => {
    vi.stubGlobal("fetch", agentStub("https://bella.example.com", 401));
    const rc = await cmdVerify({ url: "https://bella.example.com" });
    expect(rc).toBe(0);
    const out = stdout();
    expect(out).toContain("[PASS] signature gate strict — unsigned calls rejected");
    expect(out).toContain("verify: 6 passed, 0 warned, 0 failed");
  });

  it("WARNs (exit 0) when the agent answers the unsigned probe", async () => {
    vi.stubGlobal("fetch", agentStub("http://localhost:8080", 200));
    const rc = await cmdVerify({ url: "http://localhost:8080" });
    expect(rc).toBe(0);
    const out = stdout();
    expect(out).toContain(`[WARN] signature gate ${UNSIGNED_ACCEPTED_HINT}`);
    expect(out).toContain("verify: 5 passed, 1 warned, 0 failed");
  });

  it("FAILs (exit 1) on a status that is neither rejection nor answer", async () => {
    vi.stubGlobal("fetch", agentStub("http://localhost:8080", 500));
    const rc = await cmdVerify({ url: "http://localhost:8080" });
    expect(rc).toBe(1);
    expect(stdout()).toContain("[FAIL] signature gate status 500");
  });

  it("WARNs (exit 0) when a slow warn-mode brain times out the unsigned probe", async () => {
    // The smoke probe answered 200, so the agent is up; the unsigned probe
    // timing out inside the brain must not turn a passing verify into exit 1.
    vi.stubGlobal("fetch", agentStub("http://localhost:8080", "timeout"));
    const rc = await cmdVerify({ url: "http://localhost:8080" });
    expect(rc).toBe(0);
    const out = stdout();
    expect(out).toContain("[PASS] message/send");
    expect(out).toContain(`[WARN] signature gate ${UNSIGNED_TIMED_OUT_HINT}`);
    expect(out).not.toContain("agent unreachable");
    expect(out).toContain("verify: 5 passed, 1 warned, 0 failed");
  });

  it("runs after the four existing rungs and leaves them untouched", async () => {
    vi.stubGlobal("fetch", agentStub("http://localhost:8080", 200));
    await cmdVerify({ url: "http://localhost:8080" });
    const names = stdout()
      .split("\n")
      .filter((l) => /^\s+\[(PASS|WARN|FAIL)\]/.test(l))
      .map((l) => l.replace(/^\s+\[\w+\]\s+/, ""));
    expect(names.map((n) => n.split(" ")[0])).toEqual([
      "card",
      "message/send",
      "unknown-method",
      "HTTPS",
      "card",
      "signature",
    ]);
  });
});

/**
 * An ABSENT `A2A-Version` header MEANS 0.3 under the spec's own rule, so an
 * unversioned probe is a 0.3 client. A strict 1.0 agent could then reject it on
 * VERSION grounds — and this probe exists to measure exactly one thing, whether
 * the agent refuses a caller who proved nothing. Two different refusals arriving
 * as the same status is the failure being prevented.
 */
describe("the gate probe introduces itself as a 1.0 client", () => {
  it("sends A2A-Version: 1.0", async () => {
    let seen: Record<string, string> | undefined;
    await probeUnsignedSend("https://a.example.com", async (_u, _b, _t, headers) => {
      seen = headers;
      return { status: 401 };
    });
    expect(seen).toEqual({ "A2A-Version": "1.0" });
  });
});
