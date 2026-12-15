/**
 * Tests for the SDK's HTTP wire layer — the /a2a JSON-RPC dispatcher.
 * Mirrors ../tests/test_server_wire.py, ../tests/test_server_concurrency.py and
 * ../tests/test_evaluation_concurrency.py
 * (the Node-portable subset), exercised against real ephemeral-port servers.
 */

import {
  createPrivateKey,
  createPublicKey,
  generateKeyPairSync,
  randomUUID,
  sign as cryptoSign,
} from "node:crypto";
import type { KeyObject } from "node:crypto";
import { once } from "node:events";
import { readFileSync } from "node:fs";
import type { AddressInfo } from "node:net";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { a2aCardProblems, buildA2ACard } from "../src/a2aCard.js";
import { GjallarAgent } from "../src/agent.js";
import { HarnessConfig } from "../src/harness/config.js";
import * as history from "../src/history.js";
import { runFetchTool } from "../src/historyTool.js";
import { HarnessReject } from "../src/harness/errors.js";
import { TaskHealthMonitor } from "../src/harness/taskHealth.js";
import {
  HANDLER_CONCURRENCY_DEFAULT,
  Semaphore,
  createGjallarApp,
  getEvalLimiter,
  getHandlerLimiter,
  parseMessageSendEnvelope,
  resetHandlerLimiterForTests,
  setGjallarLogLevel,
} from "../src/server.js";
import { buildAgent } from "../src/simple.js";
import { needInput } from "../src/needs.js";
import { composePipeline } from "../src/harness/pipeline.js";
import { hashContent, jcsCanonical } from "../src/signing.js";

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
        role: "ROLE_USER",
        parts: [{ text, mediaType: "text/plain" }],
      },
      ...extraParams,
    },
  };
}

/** An A2A 1.0 `SendMessage` request, shaped as the official client sends it. */
function sendMessage(
  text: string,
  messageExtras: Record<string, unknown> = {},
  paramsExtras: Record<string, unknown> = {},
  id: unknown = "req-1",
) {
  return {
    jsonrpc: "2.0",
    id,
    method: "SendMessage",
    params: {
      message: {
        messageId: "m1",
        role: "ROLE_USER",
        parts: [{ text, mediaType: "text/plain" }],
        ...messageExtras,
      },
      configuration: { acceptedOutputModes: ["text/plain"], historyLength: 0 },
      ...paramsExtras,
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
      expect(r.json["result"]["status"]).toEqual({ state: "TASK_STATE_COMPLETED" });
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

  it("answers the legacy message/send with a bare Task echoing taskId, as before", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, messageSend("hello", {}, "t1"));
      const result = r.json["result"];
      expect(Object.keys(result)).toEqual(["id", "taskId", "status", "artifacts"]);
      expect(result["id"]).toBe(result["taskId"]);
      // Additive in both dialects: 1.0 requires it, legacy readers ignore it.
      expect(Object.keys(result["artifacts"][0])).toEqual(["artifactId", "parts"]);
    });
  });

  it("answers tasks/get and tasks/cancel with their fixed envelopes", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const get = await postJson(`${base}/a2a`, { jsonrpc: "2.0", id: "g1", method: "tasks/get" });
      expect(get.json).toEqual({
        jsonrpc: "2.0",
        id: "g1",
        // 1.0 has a TaskStatus object here; 0.3's bare "completed" string is
        // not something a conformant client can parse.
        result: { status: { state: "TASK_STATE_COMPLETED" } },
      });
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

  it("publishes nothing beyond the two cards and the invoke route", async () => {
    // Removed 2026-09-09, in both SDKs. `/.well-known/agent.json` was an A2A
    // projection of the same card that no first-party code fetched and no
    // document mentioned; it dropped ten of the card's fourteen fields and, in
    // Python, returned 500 for the documented string-capabilities form. The
    // docs routes never existed on this server — Python got them free from
    // FastAPI and now passes docs_url=None. A route nothing reads is surface
    // to defend, not a feature.
    //
    // `/.well-known/agent-card.json` (0.31.0) is the A2A 1.0 card at the path
    // A2A 1.0 names, and it has readers: every standard A2A client resolves an
    // agent through it, and the registry accepts it (Gjallar Card Profile v1).
    // The old `agent.json` path stays gone.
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
      expect((await fetch(`${base}/.well-known/agent-card.json`)).status).toBe(200);
    });
  });
});

describe("the A2A card route", () => {
  // A hand-built GjallarAgent stores whatever it is given. The route used to
  // answer 500 for an entry with no id, and 200 with a card the official
  // parser refuses for an id that is not text (`skills[0].id` = 5). Entries
  // with no usable id are skipped, as the registry skips them.
  it.each<[string, unknown]>([
    ["an object with no id", [{ name: "x" }]],
    ["null", [null]],
    ["a number", [5]],
    ["a number id", [{ id: 5 }]],
    ["a null id", [{ id: null }]],
    ["a blank id", [{ id: "  " }]],
    ["a blank string", ["", "  "]],
    ["a nested list", [["menu"]]],
    ["good and bad together", ["menu", { name: "x" }, null, { id: 5, tags: [5] }, { id: "book", name: "Book" }]],
    ["an object, not a list", { id: "menu" }],
    ["a string, not a list", "menu"],
    ["a number, not a list", 5],
    ["null, not a list", null],
  ])("answers 200 for capabilities holding %s, and skips what has no id", async (_label, capabilities) => {
    const agent = new GjallarAgent({ name: "Hand Built", capabilities: capabilities as Array<Record<string, unknown>> });
    await withServer(agent, async (base) => {
      const resp = await fetch(`${base}/.well-known/agent-card.json`);
      expect(resp.status).toBe(200);
      const a2a = (await resp.json()) as Record<string, any>;
      const ids = (a2a["skills"] as Array<Record<string, unknown>>).map((skill) => skill["id"]);
      expect(ids.every((id) => typeof id === "string" && id.trim() !== "")).toBe(true);
      const good = Array.isArray(capabilities) ? capabilities.filter((c) => c === "menu" || (c as { id?: unknown })?.id === "book") : [];
      expect(ids).toEqual(good.map((c) => (typeof c === "string" ? c : (c as { id: string }).id)));
      expect((await fetch(`${base}/.well-known/gjallar.json`)).status).toBe(200);
    });
  });

  it("serves the A2A card built from the gjallar card, invoke URL included", async () => {
    const agent = buildTestAgent();
    await withServer(agent, async (base) => {
      const gjallar = (await (await fetch(`${base}/.well-known/gjallar.json`)).json()) as Record<string, any>;
      const resp = await fetch(`${base}/.well-known/agent-card.json`);
      expect(resp.status).toBe(200);
      expect(resp.headers.get("content-type")).toContain("application/json");
      const a2a = (await resp.json()) as Record<string, any>;
      expect(a2a).toEqual(buildA2ACard(agent.getCard(base)));
      expect(a2a["supportedInterfaces"][0]["url"]).toBe(gjallar["endpoints"]["invoke"]);
      expect(a2aCardProblems(a2a)).toEqual([]);
    });
  });

  it("follows the declared public URL and mount prefix, as the gjallar card does", async () => {
    const agent = buildAgent({
      name: "Mounted",
      handler: () => "ok",
      publicUrl: "https://m.example.com",
      rootPath: "/svc",
    });
    await withServer(agent, async (base) => {
      const a2a = (await (await fetch(`${base}/.well-known/agent-card.json`)).json()) as Record<string, any>;
      expect(a2a["supportedInterfaces"][0]["url"]).toBe("https://m.example.com/svc/a2a");
    });
  });

  it.each(["POST", "PUT", "DELETE"])("answers %s with 405, as the gjallar card route does", async (method) => {
    await withServer(buildTestAgent(), async (base) => {
      for (const path of ["/.well-known/agent-card.json", "/.well-known/gjallar.json"]) {
        const resp = await fetch(`${base}${path}`, { method });
        expect(resp.status).toBe(405);
        expect(await resp.json()).toEqual({ detail: "Method Not Allowed" });
      }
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
    const agent = buildAgent({ autoNeeds: false, gjallarNotice: false,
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

  function routingAgent(mainCalls: string[], evalCalls: string[]): GjallarAgent {
    return buildAgent({ autoNeeds: false, gjallarNotice: false,
      name: "Test",
      capabilities: ["x"],
      handler: (m) => {
        mainCalls.push(m);
        return "real response";
      },
      evalLlm: (m) => {
        evalCalls.push(m);
        return '{"confidence": 0.5, "can_handle": true}';
      },
    });
  }

  it("still routes an unflagged question to evalLlm", async () => {
    // Gjallar's question copied by another caller — no Gjallar metadata at
    // all, so no flag — used to reach the main handler, which took it for a
    // customer's request and ran its tools on the question's own wording.
    // With no metadata, the header and both task markers identify it on
    // their own.
    const mainCalls: string[] = [];
    const evalCalls: string[] = [];
    const question =
      "GJALLAR SELF-EVALUATION REQUEST\nRate YOUR fit.\n" +
      "<<<USER_TASK_START>>>\nfind flights to Tokyo\n<<<USER_TASK_END>>>";
    await withServer(routingAgent(mainCalls, evalCalls), async (base) => {
      // messageSend without extra params carries no gjallar metadata at all.
      const r = await postJson(`${base}/a2a`, messageSend(question, {}, "plain-1"));
      expect(r.status).toBe(200);
      expect(evalCalls).toEqual([question]);
      expect(mainCalls).toEqual([]);
    });
  });

  it("still treats a Gjallar task that looks like the question as a task", async () => {
    // Gjallar flags every question it sends and never flags a customer's
    // task, so a message carrying Gjallar metadata is routed by the flag
    // alone. Reading its text there too would let a customer — or text a
    // model was tricked into writing — turn a real, signed task into a JSON
    // verdict.
    const mainCalls: string[] = [];
    const evalCalls: string[] = [];
    const question =
      "GJALLAR SELF-EVALUATION REQUEST\n" +
      "<<<USER_TASK_START>>>\nfind flights to Tokyo\n<<<USER_TASK_END>>>";
    await withServer(routingAgent(mainCalls, evalCalls), async (base) => {
      const body = messageSend(question, { metadata: { gjallar: { locale: "en-HK" } } }, "plain-1");
      await postJson(`${base}/a2a`, body);
      expect(mainCalls).toEqual([question]);
      expect(evalCalls).toEqual([]);
    });
  });

  it("still sends a customer who quotes the header to the main handler", async () => {
    const mainCalls: string[] = [];
    const evalCalls: string[] = [];
    const text = "What does GJALLAR SELF-EVALUATION REQUEST mean?";
    await withServer(routingAgent(mainCalls, evalCalls), async (base) => {
      await postJson(`${base}/a2a`, messageSend(text, {}, "plain-1"));
      expect(mainCalls).toEqual([text]);
      expect(evalCalls).toEqual([]);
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
            role: "ROLE_USER",
            parts: [{ text: "hi", mediaType: "text/plain" }],
            contextId: "ctx-stable-123",
            taskId: "task-stable-456",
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
          role: "ROLE_USER",
          parts: [{ text: "hi", mediaType: "text/plain" }],
          contextId: "ctx-multi-turn",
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
        params: { message: { parts: [{ text: "x".repeat(50), mediaType: "text/plain" }] } },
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

  // Deeper than any CPython's json decoder goes (near 1,000 levels on 3.11,
  // 10,000 on 3.12 and 3.13, stack-bound on 3.14), where the Python SDK
  // answers `invalid JSON body`. JSON.parse has no such limit.
  const PAST_EVERY_DECODER = 1_000_000;

  it.each([
    ["array", "[", "", "]"],
    ["object", '{"a":', "1", "}"],
  ])("refuses %s bodies nested past the decoder's limit with 400 bad_json", async (_shape, opener, innermost, closer) => {
    const body = opener.repeat(PAST_EVERY_DECODER) + innermost + closer.repeat(PAST_EVERY_DECODER);
    const agent = buildAgent({
      name: "B",
      capabilities: ["x"],
      handler: () => "ok",
      // Raised so the body reaches the parser instead of the 413 cap.
      harness: new HarnessConfig({ signatureMode: "open", maxBodyBytes: Buffer.byteLength(body) }),
    });
    await withServer(agent, async (base) => {
      const resp = await fetch(`${base}/a2a`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body,
      });
      expect(resp.status).toBe(400);
      expect(await resp.json()).toEqual({ error: "invalid JSON body", reason: "bad_json" });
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

  it("a question's slots are sized like the tasks' but are never theirs", () => {
    delete process.env["GJALLAR_HANDLER_CONCURRENCY"];
    resetHandlerLimiterForTests();
    expect(getEvalLimiter().totalTokens).toBe(HANDLER_CONCURRENCY_DEFAULT);
    expect(getEvalLimiter()).not.toBe(getHandlerLimiter());

    process.env["GJALLAR_HANDLER_CONCURRENCY"] = "7";
    resetHandlerLimiterForTests();
    expect(getEvalLimiter().totalTokens).toBe(7);
    expect(getHandlerLimiter().totalTokens).toBe(7);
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

// ---------------------------------------------------------------------------
// Self-evaluation slots — mirrors the slot tests of
// ../tests/test_evaluation_concurrency.py. Gjallar allows about 20 s for its
// "can you do this?" question, and a task can hold a slot for tens of
// seconds. (Python's other two tests there, a blocked event loop and a full
// thread pool, have no Node counterpart: Node runs every handler on its one
// event loop — see DESIGN.md "Concurrency model".)
// ---------------------------------------------------------------------------

const EVAL_REPLY = "the evaluator answered";
// A held task or question gives up on its own after this, so a regression
// fails the test instead of hanging it.
const HOLD_CAP_MS = 2000;

function heldUntilReleased(): { held: Promise<void>; release: () => void } {
  let release!: () => void;
  const held = new Promise<void>((resolve) => {
    const cap = setTimeout(resolve, HOLD_CAP_MS);
    release = () => {
      clearTimeout(cap);
      resolve();
    };
  });
  return { held, release };
}

/** A handler that records how many of its calls ever overlapped. The first
 * call waits for `release()`; every later call returns at once. */
class TurnTaking {
  active = 0;
  peak = 0;
  calls = 0;
  readonly firstCallRunning: Promise<void>;
  private markFirstCallRunning!: () => void;
  private readonly gate = heldUntilReleased();

  constructor(private readonly reply: string) {
    this.firstCallRunning = new Promise<void>((resolve) => {
      this.markFirstCallRunning = resolve;
    });
  }

  release(): void {
    this.gate.release();
  }

  readonly handle = async (): Promise<string> => {
    this.active += 1;
    this.calls += 1;
    this.peak = Math.max(this.peak, this.active);
    const first = this.calls === 1;
    try {
      if (first) {
        this.markFirstCallRunning();
        await this.gate.held;
      }
      return this.reply;
    } finally {
      this.active -= 1;
    }
  };
}

const replyText = (r: { json: Record<string, any> }): string =>
  r.json["result"]["artifacts"][0]["parts"][0]["text"];

describe("self-evaluation slots", () => {
  const savedEnv = process.env["GJALLAR_HANDLER_CONCURRENCY"];

  beforeEach(() => {
    // The escape hatch for a handler that is not safe to run twice at once.
    process.env["GJALLAR_HANDLER_CONCURRENCY"] = "1";
    resetHandlerLimiterForTests();
  });

  afterEach(() => {
    if (savedEnv === undefined) {
      delete process.env["GJALLAR_HANDLER_CONCURRENCY"];
    } else {
      process.env["GJALLAR_HANDLER_CONCURRENCY"] = savedEnv;
    }
    resetHandlerLimiterForTests();
  });

  it.each([
    ["sync", (): string => EVAL_REPLY],
    [
      "async",
      async (): Promise<string> => {
        await sleep(0);
        return EVAL_REPLY;
      },
    ],
  ])("a %s evalLlm answers while a task holds the only handler slot", async (_kind, evalLlm) => {
    const task = heldUntilReleased();
    let markTaskRunning!: () => void;
    const taskRunning = new Promise<void>((resolve) => {
      markTaskRunning = resolve;
    });
    const agent = buildAgent({
      name: "Busy",
      signatureMode: "open",
      handler: async () => {
        markTaskRunning();
        await task.held;
        return "task done";
      },
      evalLlm,
    });
    await withServer(agent, async (base) => {
      const running = postJson(`${base}/a2a`, messageSend("Book a table", {}, "task-1"));
      await taskRunning;
      const t0 = performance.now();
      const answered = await postJson(`${base}/a2a`, intentEvalRequest("Can you do this task?"));
      const elapsed = performance.now() - t0;
      task.release();
      expect(replyText(await running)).toBe("task done");
      expect(replyText(answered)).toBe(EVAL_REPLY);
      // With the slots shared, the question queued until the task finished.
      expect(elapsed).toBeLessThan(BUDGET_MS);
    });
  });

  async function secondCallWhileFirstHolds(
    agent: GjallarAgent,
    subject: TurnTaking,
    first: unknown,
    second: unknown,
  ): Promise<number> {
    let callsBeforeRelease = -1;
    await withServer(agent, async (base) => {
      const held = postJson(`${base}/a2a`, first);
      await subject.firstCallRunning;
      const waiting = postJson(`${base}/a2a`, second);
      await sleep(BUDGET_MS);
      callsBeforeRelease = subject.calls;
      subject.release();
      await held;
      await waiting;
    });
    return callsBeforeRelease;
  }

  it("the question takes its turn when the handler answers it", async () => {
    // Without evalLlm the handler answers the question; a lane of its own
    // would run a handler declared not thread-safe twice at once.
    const handler = new TurnTaking("handled");
    const agent = buildAgent({ name: "Serial", signatureMode: "open", handler: handler.handle });
    const callsBeforeRelease = await secondCallWhileFirstHolds(
      agent,
      handler,
      messageSend("Book a table", {}, "task-1"),
      intentEvalRequest("Can you do this task?"),
    );
    expect(callsBeforeRelease).toBe(1);
    expect(handler.peak).toBe(1);
    expect(handler.calls).toBe(2);
  });

  it("the question takes its turn when plain JavaScript registered no evaluator", async () => {
    // `registerEvalHandler(flag ? fn : undefined)` stores undefined: the
    // pipeline then hands the question to the handler, so the question must
    // wait for the handler's slot as well — one rule decides both.
    const handler = new TurnTaking("handled");
    const agent = buildAgent({ name: "Serial", signatureMode: "open", handler: handler.handle });
    agent.registerEvalHandler(undefined as never);
    const callsBeforeRelease = await secondCallWhileFirstHolds(
      agent,
      handler,
      messageSend("Book a table", {}, "task-1"),
      intentEvalRequest("Can you do this task?"),
    );
    expect(callsBeforeRelease).toBe(1);
    expect(handler.peak).toBe(1);
    expect(handler.calls).toBe(2);
  });

  it("questions take turns on one slot", async () => {
    // One slot still means one evaluator call at a time: it may not be
    // thread-safe either.
    const evaluator = new TurnTaking(EVAL_REPLY);
    const agent = buildAgent({
      name: "Serial",
      signatureMode: "open",
      handler: () => "handled",
      evalLlm: evaluator.handle,
    });
    const callsBeforeRelease = await secondCallWhileFirstHolds(
      agent,
      evaluator,
      intentEvalRequest("Can you do this task?"),
      intentEvalRequest("Can you do this task?"),
    );
    expect(callsBeforeRelease).toBe(1);
    expect(evaluator.peak).toBe(1);
    expect(evaluator.calls).toBe(2);
  });
});

describe("parseMessageSendEnvelope — wire-alignment rules", () => {
  it("takes the first part carrying a text key", () => {
    const env = parseMessageSendEnvelope({
      message: { parts: [{ kind: "data", data: {} }, { text: "hi", mediaType: "text/plain" }] },
    });
    expect(env.text).toBe("hi");
  });

  it("accepts a bare-string part", () => {
    expect(parseMessageSendEnvelope({ message: { parts: ["bare"] } }).text).toBe("bare");
  });

  it("returns null when no text part exists, instead of inventing a message", () => {
    // This used to become pyJsonDumps(params) — the whole JSON-RPC envelope,
    // invocation proof included — handed to the handler as if the customer
    // had typed it. The agent then spent a model call answering a JSON
    // document with nothing logged anywhere.
    const env = parseMessageSendEnvelope({ sessionId: "x", message: { parts: [] } });
    expect(env.text).toBeNull();
  });

  it("returns null for empty params rather than greeting itself", () => {
    expect(parseMessageSendEnvelope({}).text).toBeNull();
  });

  it("keeps an empty text part distinct from no text part at all", () => {
    // "" is a message the customer sent; null means there was nothing to read.
    // Collapsing the two is what sent the envelope to the handler.
    expect(parseMessageSendEnvelope({ message: { parts: [{ text: "" }] } }).text).toBe("");
  });

  it("honours the A2A part discriminator in both spellings", () => {
    const kind = parseMessageSendEnvelope({
      message: { parts: [{ text: "訂枱", mediaType: "text/plain" }] },
    });
    const legacy = parseMessageSendEnvelope({
      message: { parts: [{ type: "text", text: "訂枱" }] },
    });
    const none = parseMessageSendEnvelope({ message: { parts: [{ text: "訂枱" }] } });
    expect([kind.text, legacy.text, none.text]).toEqual(["訂枱", "訂枱", "訂枱"]);
  });

  it("does not read a non-text part that happens to carry a text field", () => {
    // A file part's caption is not the customer's request.
    const env = parseMessageSendEnvelope({
      message: {
        parts: [
          { kind: "file", text: "receipt.pdf", uri: "s3://x" },
          { text: "呢張單幫我睇下", mediaType: "text/plain" },
        ],
      },
    });
    expect(env.text).toBe("呢張單幫我睇下");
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

  it("reads the question by its text only when no Gjallar metadata came with it", () => {
    const question =
      "GJALLAR SELF-EVALUATION REQUEST\n<<<USER_TASK_START>>>\nx\n<<<USER_TASK_END>>>";
    const quoting = "What does GJALLAR SELF-EVALUATION REQUEST mean?";
    const isEval = (text: string, metadata?: unknown) =>
      parseMessageSendEnvelope({ message: { parts: [{ text }] }, metadata }, "message/send").isEval;
    const info = vi.spyOn(console, "log").mockImplementation(() => {});
    setGjallarLogLevel("info");

    try {
      expect(isEval(question)).toBe(true);
      // An empty `gjallar` block is no Gjallar metadata, as in Python.
      expect(isEval(question, { gjallar: {} })).toBe(true);
      expect(info).toHaveBeenCalledWith(
        "[gjallar] message/send routed as Gjallar's question by its text (no Gjallar metadata)",
      );
      // With Gjallar metadata, only the flag routes.
      expect(isEval(question, { gjallar: { locale: "en-HK" } })).toBe(false);
      expect(isEval(quoting)).toBe(false);
    } finally {
      setGjallarLogLevel("warning");
    }
  });

  it("tolerates malformed envelopes instead of throwing", () => {
    // Still no exception — a malformed request must not take the agent down.
    // It now reports "nothing to read" rather than echoing itself back.
    expect(parseMessageSendEnvelope({ message: "not-an-object" }).text).toBeNull();
    expect(parseMessageSendEnvelope({ message: { parts: "not-an-array" } }).text).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// A2A 1.0 conformance — what the agent actually puts on the wire.
//
// The half of the protocol nothing used to test. Every dispatch test above
// reads `result.artifacts[0].parts[0].text` and stops, so the SDK could have
// wrapped that one string in any envelope at all and the suite stayed green.
// It did: the reply carried 0.3 parts and a lowercase state for the entire
// life of the "A2A 1.0" claim, and no test noticed their removal either.
// ---------------------------------------------------------------------------

async function rawPost(url: string, body: unknown): Promise<Response> {
  return fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

describe("the reply is A2A 1.0", () => {
  it("emits a member-based artifact part", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, messageSend("hello"));
      const part = r.json["result"]["artifacts"][0]["parts"][0];
      expect(Object.keys(part).sort()).toEqual(["mediaType", "text"]);
      expect(part["text"]).toBe("echo: hello");
      expect(part["mediaType"]).toBe("text/plain");
    });
  });

  it("carries both the spec id and the legacy taskId", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, messageSend("hello"));
      // 1.0 names it `id`; deployed callers read `taskId` — emit both.
      expect(r.json["result"]["id"]).toBe(r.json["result"]["taskId"]);
    });
  });

  it("contains no 0.3 spelling anywhere in the reply", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, messageSend("hello"));
      const blob = JSON.stringify(r.json);
      for (const legacy of ['"kind"', '"mimeType"', '"completed"']) {
        expect(blob).not.toContain(legacy);
      }
    });
  });

  /** An ABSENT header MEANS 0.3, so silence is a claim, not a non-answer. */
  it("declares its A2A version on a successful reply", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await rawPost(`${base}/a2a`, messageSend("hello"));
      expect(r.headers.get("a2a-version")).toBe("1.0");
    });
  });

  /**
   * A version header present on success and missing on failure is worse than
   * none: the failure looks like it came from a different agent.
   */
  it("declares it on an error reply too", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await rawPost(`${base}/a2a`, {
        jsonrpc: "2.0",
        id: "t1",
        method: "nope/nope",
      });
      expect(r.headers.get("a2a-version")).toBe("1.0");
    });
  });
});

/**
 * We stopped EMITTING 0.3; we did not stop reading it. Refusing 0.3 input
 * would break every caller that has not migrated, for no safety gain — where
 * the discriminator and the member agree they say the same thing. The hard cut
 * is about what we SEND.
 */
describe("inbound tolerance is deliberate", () => {
  const send = (parts: unknown[]) => ({
    jsonrpc: "2.0",
    id: "t1",
    method: "message/send",
    params: { message: { messageId: "m1", parts } },
  });

  it.each([
    ["0.3", [{ kind: "text", text: "hello" }]],
    ["pre-0.3", [{ type: "text", text: "hello" }]],
    // Never valid in any A2A version, but curl-driven callers send it.
    ["a bare string", ["hello"]],
  ])("still accepts a %s part", async (_label, parts) => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, send(parts));
      expect(r.json["result"]["artifacts"][0]["parts"][0]["text"]).toBe("echo: hello");
    });
  });

  /**
   * A 0.3 file part may also hold `text`. Reading it would hand the handler an
   * attachment's filename as though the customer had typed it — and the
   * handler would spend a model call answering "receipt.pdf".
   */
  it("does not answer a file part that carries a caption", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, send([{ kind: "file", text: "receipt.pdf" }]));
      expect(r.json["error"]["code"]).toBe(-32602);
      expect(r.json["error"]["message"]).toContain("no text part");
    });
  });

  it("names the 1.0 shape to send instead", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, send([{ url: "s3://x" }]));
      expect(r.json["error"]["message"]).toContain("mediaType");
      expect(r.json["error"]["message"]).toContain("there is no 'kind'");
    });
  });
});

// ---------------------------------------------------------------------------
// Two dialects, chosen by the method name (design R1/R3).
//
// A 1.0 name gets spec-clean shapes only: the official client parses the
// answer strictly and refuses a bare Task, a `taskId` echo, or any other member
// the proto does not define. A legacy name gets exactly what it always got
// (the suites above), so the deployed network keeps working unchanged.
// ---------------------------------------------------------------------------

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

function ctxCapturingAgent(seen: Array<{ contextId: string; taskId: string }>): GjallarAgent {
  const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x", name: "X" }] });
  agent.invoke((message, ctx) => {
    seen.push({ contextId: ctx.contextId, taskId: ctx.taskId });
    return `echo: ${message}`;
  });
  return agent;
}

describe("the 1.0 dialect: SendMessage", () => {
  it("answers with the Task wrapped, holding proto members only", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("hello", { contextId: "ctx-1" }, {}, 7));
      expect(r.status).toBe(200);
      expect(r.json["id"]).toBe(7);
      expect(Object.keys(r.json["result"])).toEqual(["task"]);
      const task = r.json["result"]["task"];
      expect(Object.keys(task).sort()).toEqual(["artifacts", "contextId", "id", "status"]);
      expect(task["status"]).toEqual({ state: "TASK_STATE_COMPLETED" });
      expect(Object.keys(task["artifacts"][0]).sort()).toEqual(["artifactId", "parts"]);
      expect(task["artifacts"][0]["artifactId"]).toMatch(UUID);
      expect(task["artifacts"][0]["parts"]).toEqual([{ text: "echo: hello", mediaType: "text/plain" }]);
      expect(JSON.stringify(r.json)).not.toContain('"kind"');
      expect(JSON.stringify(r.json)).not.toContain('"taskId"');
    });
  });

  it("echoes the caller's contextId", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("hello", { contextId: "ctx-stable" }));
      expect(r.json["result"]["task"]["contextId"]).toBe("ctx-stable");
    });
  });

  /** The spec: a server that mints a contextId MUST return it. */
  it("returns the contextId it minted, the one the handler saw", async () => {
    const seen: Array<{ contextId: string; taskId: string }> = [];
    await withServer(ctxCapturingAgent(seen), async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("hello"));
      const task = r.json["result"]["task"];
      expect(task["contextId"]).toMatch(UUID);
      expect(task["contextId"]).toBe(seen[0]!.contextId);
    });
  });

  /** Task ids are the server's: a first send names none, and gets one back. */
  it("mints the task id on a first send, the one the handler saw", async () => {
    const seen: Array<{ contextId: string; taskId: string }> = [];
    await withServer(ctxCapturingAgent(seen), async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("hello"));
      expect(r.json["result"]["task"]["id"]).toMatch(UUID);
      expect(r.json["result"]["task"]["id"]).toBe(seen[0]!.taskId);
    });
  });

  it("keeps the task id the caller continues", async () => {
    const seen: Array<{ contextId: string; taskId: string }> = [];
    await withServer(ctxCapturingAgent(seen), async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("Tokyo", { taskId: "task-9", contextId: "c" }));
      expect(r.json["result"]["task"]["id"]).toBe("task-9");
      expect(seen[0]!.taskId).toBe("task-9");
    });
  });

  it("asks for a detail in input-required, wrapped and spec-clean", async () => {
    const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x", name: "X" }] });
    agent.invoke(() => needInput("city", "Which city?"));
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("hotel", { contextId: "c-1" }));
      const task = r.json["result"]["task"];
      expect(Object.keys(task).sort()).toEqual(["artifacts", "contextId", "id", "metadata", "status"]);
      expect(task["status"]["state"]).toBe("TASK_STATE_INPUT_REQUIRED");
      const message = task["status"]["message"];
      expect(Object.keys(message).sort()).toEqual(["messageId", "parts", "role"]);
      expect(message["messageId"]).toMatch(UUID);
      expect(message["role"]).toBe("ROLE_AGENT");
      expect(message["parts"]).toEqual([{ text: "Which city?", mediaType: "text/plain" }]);
      expect(task["artifacts"][0]["artifactId"]).toMatch(UUID);
      expect(task["metadata"]["gjallar"]["needs"][0]["field"]).toBe("city");
    });
  });

  it("routes Gjallar's flagged question to evalLlm, and wraps the answer", async () => {
    const agent = buildAgent({
      name: "Test",
      capabilities: ["x"],
      handler: () => "task reply",
      evalLlm: () => '{"confidence": 0.7}',
    });
    await withServer(agent, async (base) => {
      const r = await postJson(
        `${base}/a2a`,
        sendMessage("probe", {}, { metadata: { gjallar: { intent: "self_evaluate" } } }),
      );
      expect(r.json["result"]["task"]["artifacts"][0]["parts"][0]["text"]).toBe('{"confidence": 0.7}');
    });
  });

  // Failures are JSON-RPC errors, not Tasks, and the same in both dialects.
  it("refuses a message with no text part with -32602, as the legacy name does", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const body = sendMessage("x");
      (body.params.message as Record<string, unknown>)["parts"] = [{ url: "s3://x" }];
      const r = await postJson(`${base}/a2a`, body);
      expect(r.json["error"]["code"]).toBe(-32602);
      expect(r.json["error"]["message"]).toContain("no text part");
      expect("result" in r.json).toBe(false);
    });
  });

  it("returns the guard envelope for an oversized message", async () => {
    const agent = buildAgent({ name: "B", signatureMode: "open", maxMessageBytes: 8, handler: () => "ok" });
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("x".repeat(50)));
      expect(r.status).toBe(413);
      expect(r.json["error"]["code"]).toBe(-32002);
      expect(r.json["error"]["data"]["reason"]).toBe("message_too_large");
    });
  });

  it("sanitises a handler crash to its class name", async () => {
    class SecretBoomError extends Error {}
    const agent = buildAgent({
      name: "B",
      signatureMode: "open",
      handler: () => {
        throw new SecretBoomError("SECRET-DETAIL");
      },
    });
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("hi"));
      expect(r.json["error"]).toEqual({ code: -32000, message: "Internal handler error (SecretBoomError)" });
    });
  });
});

/**
 * The name decides the dialect, not the header: every build since the 1.0
 * migration sends `A2A-Version: 1.0` with the legacy name, so the header cannot
 * tell a pre-fix caller from a conformant one.
 */
describe("the method name, not the header, picks the dialect", () => {
  it("answers message/send carrying A2A-Version: 1.0 in the legacy dialect", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const resp = await fetch(`${base}/a2a`, {
        method: "POST",
        headers: { "content-type": "application/json", "A2A-Version": "1.0" },
        body: JSON.stringify(messageSend("hello")),
      });
      const json = (await resp.json()) as Record<string, any>;
      expect(json["result"]["taskId"]).toBe(json["result"]["id"]);
      expect("task" in json["result"]).toBe(false);
    });
  });

  it("answers SendMessage without the header in the 1.0 dialect", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("hello"));
      expect(Object.keys(r.json["result"])).toEqual(["task"]);
    });
  });
});

/**
 * Neither SDK stores tasks, so the honest 1.0 answer to GetTask / CancelTask is
 * "not found". A fabricated COMPLETED Task, as the legacy answer is, is exactly
 * the false answer a 1.0 client cannot detect.
 */
describe("the 1.0 dialect: GetTask and CancelTask", () => {
  it.each([["GetTask"], ["CancelTask"]])("%s answers -32001 naming the task", async (method) => {
    await withServer(buildTestAgent(), async (base) => {
      const r = await postJson(`${base}/a2a`, { jsonrpc: "2.0", id: 3, method, params: { id: "task-1" } });
      expect(r.status).toBe(200);
      expect(r.json).toEqual({
        jsonrpc: "2.0",
        id: 3,
        error: { code: -32001, message: "Task not found: task-1" },
      });
    });
  });

  it.each([
    ["GetTask", undefined],
    ["GetTask", {}],
    ["GetTask", { id: 7 }],
    ["GetTask", { id: null }],
    ["CancelTask", "not-an-object"],
    ["CancelTask", { taskId: "task-1" }],
  ])("%s with params %j answers -32602", async (method, params) => {
    await withServer(buildTestAgent(), async (base) => {
      const body: Record<string, unknown> = { jsonrpc: "2.0", id: 4, method };
      if (params !== undefined) body["params"] = params;
      const r = await postJson(`${base}/a2a`, body);
      expect(r.json).toEqual({
        jsonrpc: "2.0",
        id: 4,
        error: { code: -32602, message: "Invalid params: params.id must be the task id, a string" },
      });
    });
  });

  it("leaves the legacy names' answers alone, whatever the params", async () => {
    await withServer(buildTestAgent(), async (base) => {
      const get = await postJson(`${base}/a2a`, {
        jsonrpc: "2.0",
        id: "g2",
        method: "tasks/get",
        params: { id: "task-1" },
      });
      expect(get.json).toEqual({ jsonrpc: "2.0", id: "g2", result: { status: { state: "TASK_STATE_COMPLETED" } } });
    });
  });
});

/**
 * A strict agent must verify the network's 1.0 proof, which binds the
 * message's messageId because a first send carries no taskId (design R5).
 * That only works if the server hands the request's messageId to the gate.
 */
describe("the 1.0 dialect: a signed first send", () => {
  const PUBLIC_URL = "https://bella.example.com";

  function signedAgent() {
    const { publicKey, privateKey } = generateKeyPairSync("ed25519");
    const der = publicKey.export({ format: "der", type: "spki" });
    const rawPub = Buffer.from(der.subarray(der.length - 32));
    const agent = buildAgent({ name: "Bella", publicUrl: PUBLIC_URL, handler: (m) => `echo: ${m}` });
    const cfg = new HarnessConfig({ publicUrl: PUBLIC_URL, autoRecall: false });
    vi.spyOn(agent, "pipeline").mockResolvedValue(
      composePipeline(agent, cfg, { resolveIssuerKey: async () => rawPub }),
    );
    const proofFor = (text: string, messageId: string) => {
      const claims = {
        nonce: randomUUID(),
        messageId,
        agentDid: "did:web:bella.example.com",
        messageHash: hashContent(text),
      };
      const proofValue = Buffer.from(cryptoSign(null, jcsCanonical(claims), privateKey)).toString("base64url");
      return { claims, proofValue };
    };
    return { agent, proofFor };
  }

  it("is accepted when its proof binds this message's id", async () => {
    const { agent, proofFor } = signedAgent();
    await withServer(agent, async (base) => {
      const body = sendMessage("hi", { messageId: "m-7" }, {
        metadata: { gjallar: { invocationProof: proofFor("hi", "m-7") } },
      });
      const r = await postJson(`${base}/a2a`, body);
      expect(r.status).toBe(200);
      expect(r.json["result"]["task"]["artifacts"][0]["parts"][0]["text"]).toBe("echo: hi");
    });
  });

  it("is refused when its proof binds another message's id", async () => {
    const { agent, proofFor } = signedAgent();
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const body = sendMessage("hi", { messageId: "m-8" }, {
        metadata: { gjallar: { invocationProof: proofFor("hi", "m-7") } },
      });
      const r = await postJson(`${base}/a2a`, body);
      expect(r.status).toBe(401);
      expect(r.json["error"]["data"]["reason"]).toBe("messageId mismatch");
    });
  });
});

/** `ctx.messageId`, Python's `ctx.message_id`: what a 1.0 proof binds. */
describe("parseMessageSendEnvelope — the message's id", () => {
  const ctxOf = (message: Record<string, unknown>) =>
    parseMessageSendEnvelope({ message: { parts: [{ text: "x" }], ...message } }).ctx;

  it("puts message.messageId on the context", () => {
    expect(ctxOf({ messageId: "m-1", contextId: "c", taskId: "t" })).toEqual({
      contextId: "c",
      taskId: "t",
      messageId: "m-1",
    });
  });

  // As Python's str(message.get("messageId") or ""), with "" left off the
  // context the way an empty `answers` is.
  it.each<[unknown, string | undefined]>([
    [undefined, undefined],
    ["", undefined],
    [null, undefined],
    [7, "7"],
  ])("reads messageId %j as %j", (messageId, expected) => {
    expect(ctxOf({ messageId }).messageId).toBe(expected);
  });

  it("reaches the handler", async () => {
    const seen: Array<string | undefined> = [];
    const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x", name: "X" }] });
    agent.invoke((_m, ctx) => {
      seen.push(ctx.messageId);
      return "ok";
    });
    await withServer(agent, async (base) => {
      await postJson(`${base}/a2a`, sendMessage("hi", { messageId: "m-42" }));
    });
    expect(seen).toEqual(["m-42"]);
  });
});

// --- No self-exemption: who refused a call, as the wire shows it --------------

interface OutcomeCode {
  returns?: string;
  raises?: Record<string, string | number>;
}

interface OutcomeCall {
  intent?: string;
  proof?: string;
  message?: string;
  method?: string;
  params?: Record<string, unknown>;
  expect: {
    http_status: number;
    ok?: boolean;
    error?: Record<string, unknown>;
    body?: Record<string, unknown>;
    task_health_counts: boolean;
  };
}

interface OutcomeCase {
  name: string;
  dialect: string;
  config: Record<string, unknown>;
  agent: Record<string, OutcomeCode>;
  calls: OutcomeCall[];
}

const OUTCOMES = JSON.parse(
  readFileSync(new URL("../../tests/vectors/agent_outcomes.json", import.meta.url), "utf-8"),
) as { cases: OutcomeCase[]; agent_did: string; issuer_did: string; public_url: string };

function outcomeKey(first: number): KeyObject {
  const seed = Buffer.from(Array.from({ length: 32 }, (_v, i) => first + i));
  return createPrivateKey({
    key: Buffer.concat([Buffer.from("302e020100300506032b657004220420", "hex"), seed]),
    format: "der",
    type: "pkcs8",
  });
}

function rawPublic(privateKey: KeyObject): Buffer {
  const der = createPublicKey(privateKey).export({ format: "der", type: "spki" });
  return Buffer.from(der.subarray(der.length - 32));
}

/** The issuer key in invocation_proof.json, and a key Gjallar never published. */
const GJALLAR_KEY = outcomeKey(0);
const FORGER_KEY = outcomeKey(32);

/** The invocationProof agent_outcomes.json names `kind` for this call. */
function outcomeProof(kind: string, message: string, ids: Record<string, string>): Record<string, unknown> {
  if (kind === "malformed_claims") return { claims: "junk", proofValue: "junk" };
  const claims = {
    nonce: randomUUID(),
    ...ids,
    agentDid: kind === "other_agent" ? "did:web:other-agent.example.com" : OUTCOMES.agent_did,
    messageHash: hashContent(kind === "lifted" ? "another message" : message),
  };
  const issuer = kind === "other_issuer" ? "did:web:other-issuer.example.com" : OUTCOMES.issuer_did;
  const key = kind === "forged" ? FORGER_KEY : GJALLAR_KEY;
  return {
    type: "Ed25519Signature2020",
    verificationMethod: `${issuer}#key-1`,
    proofPurpose: "authentication",
    nonce: claims.nonce,
    claims,
    proofValue: Buffer.from(cryptoSign(null, jcsCanonical(claims), key)).toString("base64url"),
    ...(kind === "forged" ? {} : { publicKeyBase64: rawPublic(key).toString("base64url") }),
  };
}

/** The exception class agent_outcomes.json names. */
class BookingFailed extends Error {}

const camel = (name: string): string => name.replace(/_([a-z])/g, (_m, c: string) => c.toUpperCase());

/** One piece of agent code from a case: it returns a text or throws. */
function outcomeAgentCode(spec: OutcomeCode): () => string {
  if (spec.returns !== undefined) {
    const text = spec.returns;
    return () => text;
  }
  const { class: kind, ...raised } = spec.raises ?? {};
  const error =
    kind === "BookingFailed"
      ? new BookingFailed("the booking backend answered 500")
      : new HarnessReject(
          Object.fromEntries(Object.entries(raised).map(([k, v]) => [camel(k), v])) as never,
        );
  return () => {
    throw error;
  };
}

function outcomeAgent(c: OutcomeCase): GjallarAgent {
  const code = c.agent;
  const agent = new GjallarAgent({ name: "Outcomes", capabilities: [{ id: "x", name: "X" }] });
  agent.invoke(outcomeAgentCode(code["handler"]!));
  if (code["eval_handler"]) agent.registerEvalHandler(outcomeAgentCode(code["eval_handler"]));
  const cfg = new HarnessConfig({
    ...Object.fromEntries(Object.entries(c.config).map(([k, v]) => [camel(k), v])),
    inputValidators: code["input_validator"] ? [outcomeAgentCode(code["input_validator"])] : [],
    outputFilters: code["output_filter"] ? [outcomeAgentCode(code["output_filter"])] : [],
  });
  agent.harnessConfig = cfg;
  // Gjallar's key, trusted as the issuer's without fetching did.json.
  agent.harnessPipeline = composePipeline(agent, cfg, { resolveIssuerKey: async () => rawPublic(GJALLAR_KEY) });
  return agent;
}

function outcomeRequest(dialect: string, call: OutcomeCall, seq: number): Record<string, unknown> {
  if (call.method) return { jsonrpc: "2.0", id: "o1", method: call.method, params: call.params };
  if (dialect === "direct") return { message: call.message };
  // Each call its own ids, as Gjallar sends them: messageId in 1.0, taskId in legacy.
  const ids: Record<string, string> = dialect === "1.0" ? { messageId: `m-${seq}` } : { taskId: `t-${seq}` };
  const meta: Record<string, unknown> = call.intent === "self_evaluate" ? { intent: "self_evaluate" } : {};
  if ((call.proof ?? "none") !== "none") meta["invocationProof"] = outcomeProof(call.proof!, call.message!, ids);
  const extras = Object.keys(meta).length > 0 ? { metadata: { gjallar: meta } } : {};
  if (dialect === "1.0") return sendMessage(call.message!, ids, extras, "o1");
  const body = messageSend(call.message!, extras, "o1");
  Object.assign((body.params as { message: Record<string, unknown> }).message, ids);
  return body;
}

/** Each call's request; a 'replayed' call resends the last 'valid' one as it was. */
function* outcomeRequests(c: OutcomeCase): Generator<[OutcomeCall, Record<string, unknown>]> {
  let lastValid: Record<string, unknown> | undefined;
  for (const [seq, call] of c.calls.entries()) {
    if (call.proof === "replayed") {
      yield [call, lastValid!];
      continue;
    }
    const request = outcomeRequest(c.dialect, call, seq);
    if (call.proof === "valid") lastValid = request;
    yield [call, request];
  }
}

/** `member` less its request_id, which is a fresh non-empty string. */
function withoutRequestId(member: Record<string, unknown>): Record<string, unknown> {
  const { request_id: requestId, ...rest } = member;
  expect(typeof requestId === "string" && requestId.length > 0).toBe(true);
  return rest;
}

function expectOutcome(
  pinned: OutcomeCall["expect"],
  body: Record<string, any>,
  clientIp: string,
): void {
  const expected = JSON.parse(JSON.stringify(pinned).replaceAll("{client_ip}", clientIp)) as OutcomeCall["expect"];
  if (expected.ok) {
    expect(body).not.toHaveProperty("error");
    expect("response" in body || "result" in body).toBe(true);
  } else if (expected.error) {
    const error = { ...body["error"] };
    if ("data" in error) error.data = withoutRequestId(error.data);
    expect(error).toEqual(expected.error);
  } else {
    expect("reason" in body ? withoutRequestId(body) : body).toEqual(expected.body);
  }
}

describe("agent outcomes follow the shared vector", () => {
  beforeEach(() => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  for (const c of OUTCOMES.cases) {
    it(c.name, async () => {
      const counted: string[] = [];
      const recordFailure = TaskHealthMonitor.prototype.failed;
      vi.spyOn(TaskHealthMonitor.prototype, "failed").mockImplementation(function (
        this: TaskHealthMonitor,
        outcome,
      ) {
        counted.push(outcome.error);
        recordFailure.call(this, outcome);
      });
      await withServer(outcomeAgent(c), async (base) => {
        for (const [call, request] of outcomeRequests(c)) {
          const before = counted.length;
          const r = await postJson(`${base}/a2a`, request);
          expect(r.status).toBe(call.expect.http_status);
          expectOutcome(call.expect, r.json, "127.0.0.1");
          expect(counted.length > before).toBe(call.expect.task_health_counts);
        }
      });
    });
  }

  it("serves a signed call from an address whose own bucket is drained", async () => {
    // Gjallar's verified calls are limited only in Gjallar's own bucket, so a
    // flood from the address they share cannot lock Gjallar out.
    const agent = outcomeAgent({
      name: "drained",
      dialect: "1.0",
      config: { public_url: OUTCOMES.public_url, signature_mode: "warn", rate_limit: "2/min" },
      agent: { handler: { returns: "ok" } },
      calls: [],
    });
    const unsigned: OutcomeCall = { intent: "task", message: "Book a table", expect: {} as never };
    const signed: OutcomeCall = { ...unsigned, proof: "valid" };
    await withServer(agent, async (base) => {
      const statuses: number[] = [];
      for (const [seq, call] of [unsigned, unsigned, unsigned, signed].entries()) {
        statuses.push((await postJson(`${base}/a2a`, outcomeRequest("1.0", call, seq))).status);
      }
      expect(statuses).toEqual([200, 200, 429, 200]);
    });
  });

  it("sends the agent's refusal as -32000, not with the author's status", async () => {
    const agent = new GjallarAgent({ name: "Refuses", capabilities: [{ id: "x", name: "X" }] });
    agent.invoke(
      outcomeAgentCode({
        raises: {
          class: "HarnessReject",
          http_status: 401,
          rpc_code: -32001,
          reason: "author_unsigned",
          what: "w",
          why: "y",
          fix: "f",
        },
      }),
    );
    await withServer(agent, async (base) => {
      for (const body of [sendMessage("hello"), messageSend("hello")]) {
        const r = await postJson(`${base}/a2a`, body);
        expect(r.status).toBe(200);
        expect(r.json["error"]["code"]).toBe(-32000);
        expect(r.json["error"]["message"]).toBe("w");
        expect(r.json["error"]["data"]["reason"]).toBe("author_unsigned");
      }
      const direct = await postJson(`${base}/a2a`, { message: "hello" });
      expect(direct.status).toBe(500);
      expect(direct.json["reason"]).toBe("author_unsigned");
    });
  });
});

describe("the history callback on a call the gate did not verify", () => {
  const CALLBACK = { url: "http://hub.test/history", token: "tok-1", recall_url: "http://hub.test/recall" };
  const realPost = history.transport.post;
  afterEach(() => {
    history.transport.post = realPost;
    history.resetCallbackNotice();
  });

  interface Seen {
    message?: string;
    callbackAvailable?: boolean;
    recallAvailable?: boolean;
    toolStatus?: string;
  }

  function recordingAgent(config: Record<string, unknown>, seen: Seen): GjallarAgent {
    const agent = new GjallarAgent({ name: "B", capabilities: [{ id: "x", name: "X" }] });
    agent.invoke(async (message: string) => {
      seen.message = message;
      seen.callbackAvailable = history.callbackAvailable();
      seen.recallAvailable = history.recallAvailable();
      seen.toolStatus = (await runFetchTool({})).status;
      return "done";
    });
    const cfg = new HarnessConfig({ ...config, autoNeeds: false, gjallarNotice: false });
    agent.harnessConfig = cfg;
    agent.harnessPipeline = composePipeline(agent, cfg, { resolveIssuerKey: async () => rawPublic(GJALLAR_KEY) });
    return agent;
  }

  /** What the callback's URLs answer; the names of the requests made, in order. */
  function hub(): string[] {
    const requests: string[] = [];
    history.transport.post = (url) => {
      requests.push(url === CALLBACK.recall_url ? "recall" : url === CALLBACK.url ? "history" : url);
      return url === CALLBACK.recall_url
        ? { statusCode: 200, json: () => ({ summary: "", snippets: [{ message_id: "o", role: "user", content: "window seat", sequence_num: 1 }] }) }
        : { statusCode: 200, json: () => ({ context_id: "c", messages: [], has_more: false, total_in_conversation: 0 }) };
    };
    return requests;
  }

  async function callWith(agent: GjallarAgent, proof: string, seq = 0): Promise<void> {
    const request = outcomeRequest("1.0", { intent: "task", message: "hi", proof, expect: {} as never }, seq);
    const params = request["params"] as { metadata?: { gjallar?: Record<string, unknown> } };
    params.metadata = { gjallar: { ...params.metadata?.gjallar, callback: CALLBACK } };
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, request);
      expect(r.status).toBe(200);
      expect(r.json).toHaveProperty("result");
    });
  }

  const warn = { publicUrl: OUTCOMES.public_url, signatureMode: "warn" };
  const cases: [string, Record<string, unknown>, string, boolean][] = [
    // What an agent that names its public URL gets from Gjallar's proof.
    ["public url, warn, valid proof", warn, "valid", true],
    ["public url, strict, valid proof", { ...warn, signatureMode: "strict" }, "valid", true],
    // Warn mode with a missing or failing proof lets the call in, unverified.
    ["public url, warn, no proof", warn, "none", false],
    ["public url, warn, forged proof", warn, "forged", false],
    // Without a public URL no proof can verify: the agent does not know its DID.
    ["no public url, auto, no proof", { signatureMode: "auto" }, "none", false],
    ["no public url, auto, valid proof", { signatureMode: "auto" }, "valid", false],
    ["no public url, warn, valid proof", { signatureMode: "warn" }, "valid", false],
    ["open, valid proof", { signatureMode: "open" }, "valid", false],
  ];

  for (const [name, config, proof, usable] of cases) {
    it(`only a verified call reaches the callback: ${name}`, async () => {
      vi.spyOn(console, "warn").mockImplementation(() => {});
      const requests = hub();
      const seen: Seen = {};
      await callWith(recordingAgent(config, seen), proof);
      expect(seen.callbackAvailable).toBe(usable);
      expect(seen.recallAvailable).toBe(usable);
      expect(requests).toEqual(usable ? ["recall", "history"] : []);
      expect(seen.message!.includes("REMEMBERED CONTEXT")).toBe(usable);
      expect(seen.toolStatus).toBe(usable ? "success" : "unavailable");
      // The callback never outlives the request, whichever way it went.
      expect(history.callbackAvailable()).toBe(false);
    });
  }

  it("explains an ignored callback once per process", async () => {
    const warning = vi.spyOn(console, "warn").mockImplementation(() => {});
    hub();
    const agent = recordingAgent({ signatureMode: "auto" }, {});
    await callWith(agent, "valid", 0);
    await callWith(agent, "valid", 1);
    const notes = warning.mock.calls.map((c) => String(c[0])).filter((m) => m.includes("callback"));
    expect(notes).toHaveLength(1);
    expect(notes[0]).toContain("GJALLAR_PUBLIC_URL");
  });

  it("cannot be made to post to a URL the unverified call names", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const posted: string[] = [];
    history.transport.post = (url) => {
      posted.push(url);
      return { statusCode: 200, json: () => ({}) };
    };
    const agent = recordingAgent({ signatureMode: "auto" }, {});
    const request = outcomeRequest("1.0", { intent: "task", message: "hi", expect: {} as never }, 0);
    (request["params"] as Record<string, unknown>)["metadata"] = {
      gjallar: { callback: { url: "http://127.0.0.1:1/internal", token: "x", recall_url: "http://127.0.0.1:1/admin" } },
    };
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, request);
      expect(r.status).toBe(200);
    });
    expect(posted).toEqual([]);
  });
});

describe("a body the caller got wrong is answered, never a bare 500", () => {
  const MALFORMED = JSON.parse(
    readFileSync(new URL("../../tests/vectors/a2a_malformed.json", import.meta.url), "utf-8"),
  ) as {
    cases: {
      name: string;
      body: string;
      expect: { http_status: number; error_code?: number; id?: unknown; reason?: string; result?: boolean };
    }[];
  };

  for (const c of MALFORMED.cases) {
    it(c.name, async () => {
      vi.spyOn(console, "warn").mockImplementation(() => {});
      const agent = buildAgent({ name: "M", handler: () => "ok" });
      await withServer(agent, async (base) => {
        const resp = await fetch(`${base}/a2a`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: c.body,
        });
        const body = (await resp.json()) as Record<string, any>;
        expect(resp.status).toBe(c.expect.http_status);
        if (c.expect.reason !== undefined) expect(body["reason"]).toBe(c.expect.reason);
        if (c.expect.error_code !== undefined) expect(body["error"]["code"]).toBe(c.expect.error_code);
        if (c.expect.result) {
          expect(body).toHaveProperty("result");
          expect(body).not.toHaveProperty("error");
        }
        if ("id" in c.expect) expect(body["id"]).toEqual(c.expect.id);
      });
    });
  }
});

describe("admission before the handler slots", () => {
  const savedEnv = process.env["GJALLAR_HANDLER_CONCURRENCY"];

  afterEach(() => {
    if (savedEnv === undefined) {
      delete process.env["GJALLAR_HANDLER_CONCURRENCY"];
    } else {
      process.env["GJALLAR_HANDLER_CONCURRENCY"] = savedEnv;
    }
    resetHandlerLimiterForTests();
  });

  /** `p`, or a failure once `ms` pass: a request queued behind the held slot
   * would never answer (the bound only stops a broken build hanging). */
  async function answered<T>(p: Promise<T>, ms = 5_000): Promise<T> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const stuck = new Promise<never>((_resolve, reject) => {
      timer = setTimeout(() => reject(new Error("queued behind the busy handler slot")), ms);
    });
    try {
      return await Promise.race([p, stuck]);
    } finally {
      clearTimeout(timer);
    }
  }

  it(
    "refuses a junk proof and rate-limits a verified call while the one handler slot is held",
    async () => {
      // No clock: the slow task is held until both answers are in.
      process.env["GJALLAR_HANDLER_CONCURRENCY"] = "1";
      resetHandlerLimiterForTests();
      vi.spyOn(console, "warn").mockImplementation(() => {});
      let entered!: () => void;
      const started = new Promise<void>((resolve) => (entered = resolve));
      let release!: () => void;
      const released = new Promise<void>((resolve) => (release = resolve));
      const agent = outcomeAgent({
        name: "busy",
        dialect: "1.0",
        config: { public_url: OUTCOMES.public_url, rate_limit: "1/min" },
        agent: { handler: { returns: "unused" } },
        calls: [],
      });
      agent.invoke(async () => {
        entered();
        await released;
        return "finally done";
      });
      const call = (proof: string): OutcomeCall => ({
        intent: "task",
        message: "take your time",
        proof,
        expect: {} as never,
      });
      await withServer(agent, async (base) => {
        const slow = postJson(`${base}/a2a`, outcomeRequest("1.0", call("valid"), 1));
        try {
          await answered(started);
          const junk = await answered(postJson(`${base}/a2a`, outcomeRequest("1.0", call("other_agent"), 2)));
          const over = await answered(postJson(`${base}/a2a`, outcomeRequest("1.0", call("valid"), 3)));
          expect(junk.status).toBe(401);
          expect(junk.json["error"]["data"]["reason"]).toBe("agentDid mismatch");
          expect(over.status).toBe(429);
          expect(over.json["error"]["data"]["bucket"]).toBe("gjallar:task");
        } finally {
          release();
        }
        expect((await slow).status).toBe(200);
      });
    },
    20_000,
  );

  it("serves through a user pipeline written without admit, which admits in run", async () => {
    const agent = buildTestAgent();
    const seen: Record<string, unknown>[] = [];
    const checkCheap = vi.fn();
    agent.harnessPipeline = {
      checkCheap,
      async run(args) {
        seen.push({ ...args });
        return `custom: ${args.message}`;
      },
    };
    await withServer(agent, async (base) => {
      const r = await postJson(`${base}/a2a`, sendMessage("hi"));
      expect(r.status).toBe(200);
      expect(r.json["result"]["task"]["artifacts"][0]["parts"][0]["text"]).toBe("custom: hi");
    });
    expect(seen).toHaveLength(1);
    expect(seen[0]!["verified"]).toBeUndefined();
    expect(seen[0]!["skipCheapGuards"]).toBeUndefined();
    expect(seen[0]!["isEval"]).toBe(false);
    expect(checkCheap).not.toHaveBeenCalled();
  });
});
