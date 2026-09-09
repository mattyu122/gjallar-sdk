/**
 * Tests for the SDK's HTTP wire layer — the /a2a JSON-RPC dispatcher.
 * Mirrors ../tests/test_server_wire.py and ../tests/test_server_concurrency.py
 * (the Node-portable subset), exercised against real ephemeral-port servers.
 */

import { once } from "node:events";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GjallarAgent } from "../src/agent.js";
import { HarnessConfig } from "../src/harness/config.js";
import {
  HANDLER_CONCURRENCY_DEFAULT,
  Semaphore,
  createGjallarApp,
  getHandlerLimiter,
  parseMessageSendEnvelope,
  resetHandlerLimiterForTests,
} from "../src/server.js";
import { buildAgent } from "../src/simple.js";

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function buildTestAgent(): GjallarAgent {
  const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x", name: "X" }] });
  agent.invoke((message) => `echo: ${message}`);
  return agent;
}

async function withServer(
  agent: GjallarAgent,
  fn: (baseUrl: string) => Promise<void>,
): Promise<void> {
  const app = createGjallarApp(agent);
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    await fn(`http://127.0.0.1:${port}`);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

async function postJson(
  url: string,
  body: unknown,
): Promise<{ status: number; json: Record<string, any> }> {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return { status: resp.status, json: (await resp.json()) as Record<string, any> };
}

function messageSend(text: string, extraParams: Record<string, unknown> = {}, id = "req-1") {
  return {
    jsonrpc: "2.0",
    id,
    method: "message/send",
    params: {
      message: {
        messageId: "m1",
        role: "user",
        parts: [{ kind: "text", text }],
        kind: "message",
      },
      ...extraParams,
    },
  };
}

function intentEvalRequest(text: string) {
  return messageSend(
    text,
    {
      metadata: {
        gjallar: { intent: "self_evaluate", expected_response_format: "json" },
      },
    },
    "eval-1",
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("/a2a JSON-RPC dispatch", () => {
  it("dispatches message/send to the invoke handler", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, messageSend("hello", {}, "t1"));
      expect(r.status).toBe(200);
      expect(r.json["jsonrpc"]).toBe("2.0");
      expect(r.json["id"]).toBe("t1");
      expect(r.json["result"]["artifacts"][0]["parts"][0]["text"]).toBe("echo: hello");
      expect(r.json["result"]["status"]).toEqual({ state: "completed" });
      expect(r.json["result"]["taskId"]).toBeTruthy();
    });
  });

  it("returns -32601 for the removed agenthub/self_evaluate method", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, {
        jsonrpc: "2.0",
        id: "t-eval-gone",
        method: "agenthub/self_evaluate",
        params: { task_id: "t", message: "hi" },
      });
      expect(r.status).toBe(200);
      expect(r.json["jsonrpc"]).toBe("2.0");
      expect(r.json["error"]["code"]).toBe(-32601);
    });
  });

  it("returns -32601 naming the unknown method", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, {
        jsonrpc: "2.0",
        id: "t4",
        method: "nonexistent/foo",
      });
      expect(r.status).toBe(200);
      expect(r.json["error"]["code"]).toBe(-32601);
      expect(r.json["error"]["message"]).toContain("nonexistent/foo");
    });
  });

  it("answers tasks/get and tasks/cancel with their fixed envelopes", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const get = await postJson(`${base}/a2a`, { jsonrpc: "2.0", id: "g1", method: "tasks/get" });
      expect(get.json).toEqual({ jsonrpc: "2.0", id: "g1", result: { status: "completed" } });
      const cancel = await postJson(`${base}/a2a`, {
        jsonrpc: "2.0",
        id: "c1",
        method: "tasks/cancel",
      });
      expect(cancel.json).toEqual({ jsonrpc: "2.0", id: "c1", result: { cancelled: true } });
    });
  });

  it("routes an eval prompt through the invoke handler by default", async () => {
    const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x", name: "X" }] });
    const received: string[] = [];
    agent.invoke((message) => {
      received.push(message);
      return '{"confidence": 0.85, "can_handle": true}';
    });
    const evalPrompt =
      "GJALLAR SELF-EVALUATION REQUEST\nUSER TASK: Book a flight\n" +
      'RESPONSE FORMAT: {"confidence": <float>, ...}';
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, intentEvalRequest(evalPrompt));
      expect(r.status).toBe(200);
      expect(received).toContain(evalPrompt);
      expect(r.json["result"]["artifacts"][0]["parts"][0]["text"]).toContain("confidence");
    });
  });

  it("rejects invalid JSON bodies with 400 bad_json", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const resp = await fetch(`${base}/a2a`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: "{not json",
      });
      expect(resp.status).toBe(400);
      expect(await resp.json()).toEqual({ error: "invalid JSON body", reason: "bad_json" });
    });
  });

  it("rejects non-object JSON bodies with 400 bad_json", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, [1, 2, 3]);
      expect(r.status).toBe(400);
      expect(r.json).toEqual({ error: "JSON body must be an object", reason: "bad_json" });
    });
  });
});

describe("legacy routes are gone", () => {
  const cases: Array<[string, string]> = [
    ["post", "/gjallar/signal"],
    ["post", "/gjallar/evaluate"],
    ["get", "/gjallar/health"],
    ["get", "/health"],
    ["post", "/gjallar/report"],
  ];

  it.each(cases)("%s %s returns 404", async (method, path) => {
    await withServer(buildTestAgent(), async (base) => {
      const resp =
        method === "get"
          ? await fetch(`${base}${path}`)
          : await fetch(`${base}${path}`, {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: "{}",
            });
      expect(resp.status).toBe(404);
      await resp.text();
    });
  });

  it("well-known card fetch still works", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const resp = await fetch(`${base}/.well-known/gjallar.json`);
      expect(resp.status).toBe(200);
      const body = (await resp.json()) as Record<string, any>;
      expect(body["name"]).toBe("Test");
      expect(body["endpoints"]).toEqual({ invoke: `${base}/a2a` });
    });
  });

  it("publishes nothing beyond the card and the invoke route", async () => {
    // Removed 2026-09-09, in both SDKs. `/.well-known/agent.json` was an A2A
    // projection of the same card that no first-party code fetched and no
    // document mentioned; it dropped ten of the card's fourteen fields and, in
    // Python, returned 500 for the documented string-capabilities form. The
    // docs routes never existed on this server — Python got them free from
    // FastAPI and now passes docs_url=None. A route nothing reads is surface
    // to defend, not a feature.
    await withServer(buildTestAgent(), async (base) => {
      for (const gone of [
        "/.well-known/agent.json",
        "/docs",
        "/redoc",
        "/openapi.json",
      ]) {
        expect((await fetch(`${base}${gone}`)).status).toBe(404);
      }
      expect((await fetch(`${base}/.well-known/gjallar.json`)).status).toBe(200);
    });
  });
});

describe("evalLlm cheap path", () => {
  it("routes eval-intent prompts to evalLlm when registered", async () => {
    const mainCalls: string[] = [];
    const cheapCalls: string[] = [];
    const agent = buildAgent({
      name: "Test",
      capabilities: ["x"],
      handler: (m) => {
        mainCalls.push(m);
        return "main handler ran (this would be wasteful for evals)";
      },
      evalLlm: (m) => {
        cheapCalls.push(m);
        return '{"confidence": 0.8, "can_handle": true}';
      },
    });
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, intentEvalRequest("AGENTHUB EVAL PROMPT..."));
      expect(r.status).toBe(200);
      expect(cheapCalls).toEqual(["AGENTHUB EVAL PROMPT..."]);
      expect(mainCalls).toEqual([]);
      expect(r.json["result"]["artifacts"][0]["parts"][0]["text"]).toContain("confidence");
    });
  });

  it("keeps regular messages on the main handler even with evalLlm registered", async () => {
    const mainCalls: string[] = [];
    const cheapCalls: string[] = [];
    const agent = buildAgent({
      name: "Test",
      capabilities: ["x"],
      handler: (m) => {
        mainCalls.push(m);
        return "real response";
      },
      evalLlm: (m) => {
        cheapCalls.push(m);
        return '{"confidence": 0.5}';
      },
    });
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, messageSend("what's on the menu?", {}, "task-1"));
      expect(r.status).toBe(200);
      expect(mainCalls).toEqual(["what's on the menu?"]);
      expect(cheapCalls).toEqual([]);
      expect(r.json["result"]["artifacts"][0]["parts"][0]["text"]).toBe("real response");
    });
  });

  it("falls through to the main handler when no evalLlm is registered", async () => {
    const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x", name: "X" }] });
    const received: string[] = [];
    agent.invoke((message) => {
      received.push(message);
      return '{"confidence": 0.5, "can_handle": true}';
    });
    expect(agent.evalHandler).toBeNull();
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, intentEvalRequest("eval prompt content"));
      expect(r.status).toBe(200);
      expect(received).toEqual(["eval prompt content"]);
    });
  });

  it("sanitizes evalLlm exceptions to the class name only", async () => {
    class EvalBoomError extends Error {}
    const secret = "SECRET-LLM-API-KEY-DO-NOT-LEAK";
    const agent = buildAgent({
      name: "Test",
      capabilities: ["x"],
      handler: () => "ok",
      evalLlm: () => {
        // Embed a sentinel in the exception; assert it does NOT hit the wire.
        throw new EvalBoomError(secret);
      },
    });
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, intentEvalRequest("eval prompt"));
      expect(r.status).toBe(200);
      expect(r.json["error"]["code"]).toBe(-32000);
      // Class name OK (it's a type, not data)
      expect(r.json["error"]["message"]).toContain("EvalBoomError");
      // The exception's payload must NOT leak
      expect(JSON.stringify(r.json)).not.toContain(secret);
    });
  });

  it("supports an async evalLlm", async () => {
    const agent = buildAgent({
      name: "Test",
      capabilities: ["x"],
      handler: () => "ok",
      evalLlm: async () => '{"confidence": 0.42, "can_handle": true}',
    });
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, intentEvalRequest("eval prompt"));
      expect(r.status).toBe(200);
      expect(r.json["result"]["artifacts"][0]["parts"][0]["text"]).toContain("0.42");
    });
  });

  it("supports a 2-arg evalLlm that receives the ctx", async () => {
    const captured: Record<string, unknown> = {};
    const agent = buildAgent({
      name: "Test",
      capabilities: ["x"],
      handler: () => "ok",
      evalLlm: (message, ctx) => {
        captured["taskId"] = ctx.taskId;
        return '{"confidence": 0.6}';
      },
    });
    await withServer(agent, async (base) => {
      const r = await postJson(
        `${base}/a2a`,
        messageSend(
          "rate yourself",
          { taskId: "task-abc", metadata: { gjallar: { intent: "self_evaluate" } } },
          "eval-2",
        ),
      );
      expect(r.status).toBe(200);
      expect(captured["taskId"]).toBe("task-abc");
    });
  });
});

describe("A2A contextId / taskId wiring", () => {
  function capturingAgent(captured: Record<string, string>): GjallarAgent {
    const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x" }] });
    agent.invoke((message, ctx) => {
      captured["sessionId"] = ctx.contextId;
      captured["taskId"] = ctx.taskId;
      return "ok";
    });
    return agent;
  }

  it("reads message.contextId / message.taskId when present", async () => {
    const captured: Record<string, string> = {};
    await withServer(capturingAgent(captured), async (base) => {
      const r = await postJson(`${base}/a2a`, {
        jsonrpc: "2.0",
        id: "t1",
        method: "message/send",
        params: {
          message: {
            messageId: "m1",
            role: "user",
            parts: [{ kind: "text", text: "hi" }],
            contextId: "ctx-stable-123",
            taskId: "task-stable-456",
            kind: "message",
          },
        },
      });
      expect(r.status).toBe(200);
      expect(captured["sessionId"]).toBe("ctx-stable-123");
      expect(captured["taskId"]).toBe("task-stable-456");
    });
  });

  it("falls back to params.sessionId when no contextId", async () => {
    const captured: Record<string, string> = {};
    await withServer(capturingAgent(captured), async (base) => {
      const r = await postJson(
        `${base}/a2a`,
        messageSend("hi", { sessionId: "legacy-sess-xyz" }, "t1"),
      );
      expect(r.status).toBe(200);
      expect(captured["sessionId"]).toBe("legacy-sess-xyz");
    });
  });

  it("keeps ctx.contextId stable across turns with the same contextId", async () => {
    const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x" }] });
    const seen: string[] = [];
    agent.invoke((message, ctx) => {
      seen.push(ctx.contextId);
      return "ok";
    });
    const payload = {
      jsonrpc: "2.0",
      id: "t",
      method: "message/send",
      params: {
        message: {
          messageId: "m",
          role: "user",
          parts: [{ kind: "text", text: "hi" }],
          contextId: "ctx-multi-turn",
          kind: "message",
        },
      },
    };
    await withServer(agent, async (base) => {
      await postJson(`${base}/a2a`, payload);
      await postJson(`${base}/a2a`, payload);
    });
    expect(seen).toEqual(["ctx-multi-turn", "ctx-multi-turn"]);
  });
});

describe("direct {message} shape", () => {
  it("returns a flat {response, taskId} envelope", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, { message: "hi", taskId: "t-direct" });
      expect(r.status).toBe(200);
      expect(r.json["response"]).toBe("echo: hi");
      expect(r.json["taskId"]).toBe("t-direct");
    });
  });

  it("sanitizes handler exceptions to the class name with HTTP 500", async () => {
    class DirectBoomError extends Error {}
    const secret = "DIRECT-SHAPE-SECRET";
    const agent = buildAgent({
      name: "Test",
      signatureMode: "open",
      handler: () => {
        throw new DirectBoomError(secret);
      },
    });
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, { message: "hi" });
      expect(r.status).toBe(500);
      expect(r.json["error"]).toBe("Internal handler error (DirectBoomError)");
      expect(JSON.stringify(r.json)).not.toContain(secret);
    });
  });
});

describe("harness guards wired into /a2a", () => {
  it("returns the guard envelope for an oversized message (JSON-RPC shape)", async () => {
    const agent = buildAgent({
      name: "B",
      signatureMode: "open",
      maxMessageBytes: 8,
      handler: () => "ok",
    });
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, {
        jsonrpc: "2.0",
        id: "1",
        method: "message/send",
        params: { message: { parts: [{ kind: "text", text: "x".repeat(50) }] } },
      });
      expect(r.status).toBe(413);
      expect(r.json["error"]["code"]).toBe(-32002);
      expect(r.json["error"]["data"]["reason"]).toBe("message_too_large");
      expect(r.json["error"]["data"]["fix"]).toBeTruthy();
      expect(r.json["error"]["data"]["request_id"]).toBeTruthy();
    });
  });

  it("returns the flat guard error for an oversized direct message", async () => {
    const agent = buildAgent({
      name: "B",
      signatureMode: "open",
      maxMessageBytes: 8,
      handler: () => "ok",
    });
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, { message: "x".repeat(50) });
      expect(r.status).toBe(413);
      expect(r.json["reason"]).toBe("message_too_large");
    });
  });

  it("returns 413 body_too_large BEFORE parsing when the raw body exceeds the cap", async () => {
    const agent = buildAgent({
      name: "B",
      handler: () => "ok",
      harness: new HarnessConfig({ signatureMode: "open", maxBodyBytes: 100 }),
    });
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, { message: "x".repeat(500) });
      expect(r.status).toBe(413);
      expect(r.json["reason"]).toBe("body_too_large");
      expect(r.json["error"]).toContain("100-byte limit");
      expect(r.json["request_id"]).toBeTruthy();
    });
  });
});

// ---------------------------------------------------------------------------
// Concurrency — a busy handler must not block the agent, and rate-rejected
// floods must be shed inline while every handler slot is saturated.
// (Node port note: only ASYNC handlers can yield the event loop; a sync
// busy-wait handler blocks everything — that is documented, not fought.)
// ---------------------------------------------------------------------------

const HANDLER_MS = 800;
// Card fetch / flood shed must complete while the slow handler is still
// running. Keep a wide margin below HANDLER_MS so the assertion is loud,
// not flaky.
const BUDGET_MS = 500;

const slowAsyncHandler = async (): Promise<string> => {
  await sleep(HANDLER_MS);
  return "finally done";
};

describe("handler concurrency", () => {
  const savedEnv = process.env["GJALLAR_HANDLER_CONCURRENCY"];

  afterEach(() => {
    if (savedEnv === undefined) {
      delete process.env["GJALLAR_HANDLER_CONCURRENCY"];
    } else {
      process.env["GJALLAR_HANDLER_CONCURRENCY"] = savedEnv;
    }
    resetHandlerLimiterForTests();
  });

  it("card fetch is not blocked by an in-flight handler", async () => {
    resetHandlerLimiterForTests();
    const agent = buildAgent({ name: "Slowpoke", signatureMode: "open", handler: slowAsyncHandler });
    await withServer(agent, async (base) => {
      // Measure the card fetch from BEFORE the invoke is scheduled: if the
      // dispatch blocked the loop, the card fetch could not complete until
      // the handler finished, so its wall-clock time would be >= HANDLER_MS.
      const t0 = performance.now();
      const invoke = postJson(`${base}/a2a`, messageSend("take your time", {}, "req-slow-1"));
      const card = await fetch(`${base}/.well-known/gjallar.json`);
      const cardElapsed = performance.now() - t0;
      const invokeResp = await invoke;
      expect(card.status).toBe(200);
      await card.text();
      expect(invokeResp.status).toBe(200);
      expect(cardElapsed).toBeLessThan(BUDGET_MS);
    });
  });

  it("rate-rejected flood is shed while handler slots are saturated", async () => {
    process.env["GJALLAR_HANDLER_CONCURRENCY"] = "1";
    resetHandlerLimiterForTests();
    const agent = buildAgent({
      name: "Busy",
      signatureMode: "open",
      handler: slowAsyncHandler,
      rateLimit: "1/min",
    });
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const slow = postJson(`${base}/a2a`, messageSend("take your time", {}, "req-slow-1"));
      await sleep(100); // let it claim the ONLY handler slot
      const t0 = performance.now();
      const flood = await postJson(`${base}/a2a`, messageSend("take your time", {}, "req-flood"));
      const floodElapsed = performance.now() - t0;
      const slowResp = await slow;
      expect(slowResp.status).toBe(200);
      expect(flood.status).toBe(429);
      // The 429 must come from the inline cheap-guard check, not after the
      // in-flight handler releases its slot.
      expect(floodElapsed).toBeLessThan(BUDGET_MS);
    });
  });

  it("limiter is env-tunable via GJALLAR_HANDLER_CONCURRENCY", () => {
    process.env["GJALLAR_HANDLER_CONCURRENCY"] = "7";
    resetHandlerLimiterForTests();
    expect(getHandlerLimiter().totalTokens).toBe(7);

    // Garbage env falls back to the default size instead of crashing.
    process.env["GJALLAR_HANDLER_CONCURRENCY"] = "not-a-number";
    resetHandlerLimiterForTests();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(getHandlerLimiter().totalTokens).toBe(HANDLER_CONCURRENCY_DEFAULT);
    expect(warn.mock.calls.some((c) => String(c[0]).includes("GJALLAR_HANDLER_CONCURRENCY"))).toBe(
      true,
    );
  });

  it("garbage env warns but unset stays silent", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});

    process.env["GJALLAR_HANDLER_CONCURRENCY"] = "one";
    resetHandlerLimiterForTests();
    expect(getHandlerLimiter().totalTokens).toBe(64);
    expect(warn.mock.calls.some((c) => String(c[0]).includes("GJALLAR_HANDLER_CONCURRENCY"))).toBe(
      true,
    );

    warn.mockClear();
    delete process.env["GJALLAR_HANDLER_CONCURRENCY"];
    resetHandlerLimiterForTests();
    expect(getHandlerLimiter().totalTokens).toBe(64);
    expect(warn.mock.calls.some((c) => String(c[0]).includes("GJALLAR_HANDLER_CONCURRENCY"))).toBe(
      false,
    );
  });

  it("semaphore hands released tokens to parked waiters first, without overshooting", async () => {
    const sem = new Semaphore(1);
    const order: string[] = [];
    await sem.acquire(); // main holds the single token
    const waiter = sem.acquire().then(() => order.push("waiter"));
    const racer = (async () => {
      await Promise.resolve();
      await sem.acquire(); // arrives after the waiter parked
      order.push("racer");
      sem.release();
    })();
    sem.release(); // main's token goes to the parked waiter, not a fresh acquire
    await waiter;
    expect(order).toEqual(["waiter"]);
    sem.release(); // waiter's token goes to the racer
    await racer;
    expect(order).toEqual(["waiter", "racer"]);
    // Every token was returned; the pool never overshot its bound.
    expect(sem.inFlight).toBe(0);
  });
});

describe("parseMessageSendEnvelope — wire-alignment rules", () => {
  it("takes the first part carrying a text key", () => {
    const env = parseMessageSendEnvelope({
      message: { parts: [{ kind: "data", data: {} }, { kind: "text", text: "hi" }] },
    });
    expect(env.text).toBe("hi");
  });

  it("accepts a bare-string part", () => {
    expect(parseMessageSendEnvelope({ message: { parts: ["bare"] } }).text).toBe("bare");
  });

  it("falls back to CPython-style json.dumps(params) when no text part exists", () => {
    // Byte-exact: Python's json.dumps uses ", " / ": " separators. This string
    // becomes the handler's message and the SizeLimitGuard's input.
    const env = parseMessageSendEnvelope({ sessionId: "x", message: { parts: [] } });
    expect(env.text).toBe('{"sessionId": "x", "message": {"parts": []}}');
  });

  it("falls back to 'Hello' only when params are empty", () => {
    expect(parseMessageSendEnvelope({}).text).toBe("Hello");
  });

  it("a falsy text value still reaches the params fallback (Python parity)", () => {
    const env = parseMessageSendEnvelope({ message: { parts: [{ text: "" }] } });
    expect(env.text).toBe('{"message": {"parts": [{"text": ""}]}}');
  });

  it("prefers message.contextId/taskId over params.sessionId/taskId", () => {
    const env = parseMessageSendEnvelope({
      sessionId: "ignored",
      taskId: "ignored",
      message: { contextId: "ctx-1", taskId: "task-1", parts: [{ text: "x" }] },
    });
    expect(env.ctx).toEqual({ contextId: "ctx-1", taskId: "task-1" });
  });

  it("falls back to params.sessionId/taskId, then mints UUIDs", () => {
    const withParams = parseMessageSendEnvelope({
      sessionId: "s", taskId: "t", message: { parts: [{ text: "x" }] },
    });
    expect(withParams.ctx).toEqual({ contextId: "s", taskId: "t" });

    const minted = parseMessageSendEnvelope({ message: { parts: [{ text: "x" }] } });
    expect(minted.ctx.contextId).toMatch(/^[0-9a-f-]{36}$/);
    expect(minted.ctx.taskId).toMatch(/^[0-9a-f-]{36}$/);
    expect(minted.ctx.contextId).not.toBe(minted.ctx.taskId);
  });

  it("routes intent=self_evaluate and exposes gjallarMeta", () => {
    const env = parseMessageSendEnvelope({
      message: { parts: [{ text: "x" }] },
      metadata: { gjallar: { intent: "self_evaluate", invocationProof: { a: 1 } } },
    });
    expect(env.isEval).toBe(true);
    expect(env.gjallarMeta["invocationProof"]).toEqual({ a: 1 });

    expect(parseMessageSendEnvelope({ message: { parts: [{ text: "x" }] } }).isEval).toBe(false);
  });

  it("tolerates malformed envelopes instead of throwing (accepted deviation)", () => {
    expect(parseMessageSendEnvelope({ message: "not-an-object" }).text).toBe(
      '{"message": "not-an-object"}',
    );
    expect(parseMessageSendEnvelope({ message: { parts: "not-an-array" } }).text).toBe(
      '{"message": {"parts": "not-an-array"}}',
    );
  });
});
