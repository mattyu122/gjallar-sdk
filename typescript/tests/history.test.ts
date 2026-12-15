/**
 * Tests for the conversation-history pull module. Mirrors
 * ../tests/test_history.py: the pure `history.fetch` contract (context
 * gating, request shape, error mapping), `recall` (consent gate, token-bound
 * identity), the auto-recall pipeline injection, and the server.ts wiring
 * that scopes the callback from `metadata.gjallar.callback` around a handler
 * call.
 */

import { once } from "node:events";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { GjallarAgent } from "../src/agent.js";
import { HarnessConfig } from "../src/harness/config.js";
import * as history from "../src/history.js";
import { Callback, HistoryPage, Message, Recollection } from "../src/history.js";
import { createGjallarApp, extractCallback } from "../src/server.js";
import { buildAgent } from "../src/simple.js";
import { everyCallVerified } from "./verifiedCalls.js";

const realPost = history.transport.post;

afterEach(() => {
  history.transport.post = realPost;
  vi.restoreAllMocks();
});

function fakeResponse(statusCode: number, payload: unknown = {}): history.HistoryResponse {
  return { statusCode, json: () => payload };
}

interface CapturedPost {
  url?: string;
  headers?: Record<string, string>;
  json?: unknown;
}

function captureTransport(statusCode: number, payload: unknown = {}): CapturedPost {
  const captured: CapturedPost = {};
  history.transport.post = (url, opts) => {
    captured.url = url;
    captured.headers = opts.headers;
    captured.json = opts.json;
    return fakeResponse(statusCode, payload);
  };
  return captured;
}

const run = <T>(cb: Callback | null, fn: () => Promise<T> | T): Promise<T> | T =>
  history.runWithCallback(cb, fn);

// ---------------------------------------------------------------------------
// fetch() context gating
// ---------------------------------------------------------------------------

describe("fetch() context gating", () => {
  it("raises outside a handler", async () => {
    expect(history.callbackAvailable()).toBe(false);
    await expect(history.fetch()).rejects.toThrow(/inside an invoke handler/);
  });

  it("callbackAvailable reflects the scoped callback", () => {
    run(new Callback({ url: "http://x/history", token: "t" }), () => {
      expect(history.callbackAvailable()).toBe(true);
    });
    expect(history.callbackAvailable()).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// fetch() request shape + response parsing
// ---------------------------------------------------------------------------

describe("fetch() wire contract", () => {
  it("POSTs the token and parses the page", async () => {
    const captured = captureTransport(200, {
      context_id: "conv-1",
      messages: [
        {
          message_id: "m1",
          role: "user",
          content: "hi",
          sequence_num: 1,
          created_at: "2026-05-29T00:00:00Z",
        },
        { message_id: "m2", role: "assistant", content: "hello", sequence_num: 2 },
      ],
      has_more: true,
      total_in_conversation: 42,
    });

    const page = await run(
      new Callback({ url: "http://hub/api/v1/agent-callback/history", token: "tok-xyz" }),
      () => history.fetch({ beforeSequence: 3, limit: 50 }),
    );

    // Request shape (wire keys stay snake_case).
    expect(captured.url).toBe("http://hub/api/v1/agent-callback/history");
    expect(captured.headers!["Authorization"]).toBe("Bearer tok-xyz");
    expect(captured.json).toEqual({ limit: 50, before_sequence: 3 });

    // Response parsing.
    expect(page.contextId).toBe("conv-1");
    expect(page.hasMore).toBe(true);
    expect(page.totalInConversation).toBe(42);
    expect(page.messages.map((m) => m.messageId)).toEqual(["m1", "m2"]);
    expect(page.messages[0]!.role).toBe("user");
    expect(page.messages[1]!.createdAt).toBeNull();
  });

  it("omits the cursor when beforeSequence is not given", async () => {
    const captured = captureTransport(200, {
      context_id: "c",
      messages: [],
      has_more: false,
      total_in_conversation: 0,
    });
    await run(new Callback({ url: "http://h/history", token: "t" }), () =>
      history.fetch({ limit: 10 }),
    );
    expect(captured.json).toEqual({ limit: 10 });
  });

  it.each([401, 403])("maps HTTP %i to PermissionError", async (status) => {
    history.transport.post = () => fakeResponse(status);
    await expect(
      run(new Callback({ url: "http://h/history", token: "t" }), () => history.fetch()),
    ).rejects.toThrow(history.PermissionError);
    history.transport.post = () => fakeResponse(status);
    await expect(
      run(new Callback({ url: "http://h/history", token: "t" }), () => history.fetch()),
    ).rejects.toThrow(String(status));
  });
});

// ---------------------------------------------------------------------------
// recall() — cross-session customer memory (L3).
//
// Contract (locked in eng review):
//   * Identity is TOKEN-BOUND, never caller-supplied — recall() takes a
//     query, not a customer/context id.
//   * CONSENT-GATED — the network unlocks it by issuing a separate
//     `recall_url` in the callback; without it, recall() refuses and never
//     hits the network.
//   * Returns a rolling SUMMARY + top-k relevant SNIPPETS, never a raw
//     transcript dump.
// ---------------------------------------------------------------------------

describe("recall() consent gate + wire contract", () => {
  it("raises outside a handler", async () => {
    expect(history.recallAvailable()).toBe(false);
    await expect(history.recall("what did we discuss last time?")).rejects.toThrow(
      /inside an invoke handler/,
    );
  });

  it("recallAvailable requires a recall_url grant", () => {
    run(new Callback({ url: "http://h/history", token: "t" }), () => {
      expect(history.callbackAvailable()).toBe(true); // fetch works
      expect(history.recallAvailable()).toBe(false); // recall does not
    });
    run(
      new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
      () => {
        expect(history.recallAvailable()).toBe(true);
      },
    );
  });

  it("refuses without a grant and never touches the network", async () => {
    const posted = { called: false };
    history.transport.post = () => {
      posted.called = true;
      return fakeResponse(200, {});
    };
    await expect(
      run(new Callback({ url: "http://h/history", token: "t" }), () => history.recall("q")),
    ).rejects.toThrow(/not available/);
    expect(posted.called).toBe(false);
  });

  it("POSTs the token, query and k — and no customer/context id", async () => {
    const captured = captureTransport(200, {
      summary: "Returning customer; prefers email; 2 past orders.",
      snippets: [
        {
          message_id: "m9",
          role: "user",
          content: "my order was late",
          sequence_num: 9,
          created_at: "2026-05-01T00:00:00Z",
        },
        { message_id: "m10", role: "assistant", content: "refund issued", sequence_num: 10 },
      ],
    });
    const mem = await run(
      new Callback({
        url: "http://hub/api/v1/agent-callback/history",
        token: "tok-xyz",
        recallUrl: "http://hub/api/v1/agent-callback/recall",
      }),
      () => history.recall("late order refund", { k: 3 }),
    );

    // POSTs to the recall_url (NOT the fetch url), token bound in the
    // header, query + k in the body, and CRUCIALLY no customer/context id —
    // the network derives identity from the token; the agent cannot name
    // anyone.
    expect(captured.url).toBe("http://hub/api/v1/agent-callback/recall");
    expect(captured.headers!["Authorization"]).toBe("Bearer tok-xyz");
    expect(captured.json).toEqual({ query: "late order refund", k: 3 });
    expect(Object.keys(captured.json as object)).not.toContain("customer_id");
    expect(Object.keys(captured.json as object)).not.toContain("context_id");

    expect(mem.summary.startsWith("Returning customer")).toBe(true);
    expect(mem.snippets.map((m) => m.messageId)).toEqual(["m9", "m10"]);
    expect(mem.snippets[0]!.role).toBe("user");
    expect(mem.snippets[1]!.createdAt).toBeNull();
  });

  it("defaults k to 5", async () => {
    const captured = captureTransport(200, { summary: "", snippets: [] });
    await run(
      new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
      () => history.recall("q"),
    );
    expect(captured.json).toEqual({ query: "q", k: 5 });
  });

  it.each([401, 403])("maps HTTP %i to PermissionError", async (status) => {
    history.transport.post = () => fakeResponse(status);
    await expect(
      run(
        new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
        () => history.recall("q"),
      ),
    ).rejects.toThrow(history.PermissionError);
  });

  it("yields an empty Recollection on an empty body, not a crash", async () => {
    history.transport.post = () => fakeResponse(200, {});
    const mem = await run(
      new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
      () => history.recall("q"),
    );
    expect(mem.summary).toBe("");
    expect(mem.snippets).toEqual([]);
  });

  it("a JSON-null recall_url keeps the gate closed (extractCallback null-collapse)", async () => {
    // Wire sends `recall_url: null` (explicit "not granted"). It must NOT
    // coerce to a truthy string and unlock recall.
    const cb = extractCallback({
      callback: { url: "http://h/history", token: "t", recall_url: null },
    });
    expect(cb).not.toBeNull();
    await run(cb, async () => {
      expect(history.recallAvailable()).toBe(false);
      await expect(history.recall("q")).rejects.toThrow(/not available/);
    });
  });

  it("a JSON-null expires_at collapses to empty, never the string 'null'", () => {
    const cb = extractCallback({
      callback: { url: "http://h/history", token: "t", expires_at: null },
    });
    expect(cb!.expiresAt).toBe("");
  });

  it("a whitespace-only recall_url keeps the gate closed and off the network", async () => {
    const posted = { called: false };
    history.transport.post = () => {
      posted.called = true;
      return fakeResponse(200, {});
    };
    await run(
      new Callback({ url: "http://h/history", token: "t", recallUrl: "   " }),
      async () => {
        expect(history.recallAvailable()).toBe(false);
        await expect(history.recall("q")).rejects.toThrow(/not available/);
      },
    );
    expect(posted.called).toBe(false);
  });

  it("a null summary becomes an empty string, never injected as 'null'", async () => {
    history.transport.post = () => fakeResponse(200, { summary: null, snippets: [] });
    const mem = await run(
      new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
      () => history.recall("q"),
    );
    expect(mem.summary).toBe("");
  });

  it.each([0, -1])("rejects non-positive k=%i fast, before the network", async (badK) => {
    await expect(
      run(
        new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
        () => history.recall("q", { k: badK }),
      ),
    ).rejects.toThrow(/k must be/);
  });

  it("propagates a non-auth HTTP error", async () => {
    history.transport.post = () => fakeResponse(500);
    await expect(
      run(
        new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
        () => history.recall("q"),
      ),
    ).rejects.toThrow(/HTTP 500/);
  });

  it("tolerates a malformed sequence_num (defaults to 0)", async () => {
    history.transport.post = () =>
      fakeResponse(200, {
        summary: "s",
        snippets: [
          { message_id: "m1", role: "user", content: "x", sequence_num: "not-an-int" },
        ],
      });
    const mem = await run(
      new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
      () => history.recall("q"),
    );
    expect(mem.snippets[0]!.sequenceNum).toBe(0);
  });
});

// ---------------------------------------------------------------------------
// Automatic cross-session memory — the harness injects recall, no handler
// code. The agent author writes a plain handler; consented L3 memory is
// prepended to the message by the pipeline before the handler runs
// (HarnessConfig.autoRecall).
// ---------------------------------------------------------------------------

describe("formatRecall / recallContext", () => {
  it("formats an empty recollection as blank", () => {
    expect(history.formatRecall(new Recollection())).toBe("");
  });

  it("renders summary and snippets", () => {
    const block = history.formatRecall(
      new Recollection({
        summary: "Returning customer.",
        snippets: [
          new Message({
            messageId: "m1",
            role: "user",
            content: "window seat please",
            sequenceNum: 1,
          }),
        ],
      }),
    );
    expect(block).toContain("REMEMBERED CONTEXT");
    expect(block).toContain("Returning customer.");
    expect(block).toContain("window seat please");
  });

  it("recallContext is blank when recall is not granted", async () => {
    expect(await history.recallContext("q")).toBe("");
  });

  it("recallContext is best-effort on failure", async () => {
    history.transport.post = () => {
      throw new Error("recall endpoint down");
    };
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const block = await run(
      new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" }),
      () => history.recallContext("q"),
    );
    expect(block).toBe(""); // failure swallowed → blank
  });
});

function grantRecall(payload: unknown): Callback {
  history.transport.post = () => fakeResponse(200, payload);
  return new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" });
}

async function runPipeline(agent: GjallarAgent, message: string, isEval = false): Promise<string> {
  const pipeline = await agent.pipeline();
  return pipeline.run({
    message,
    ctx: { contextId: "c", taskId: "t" },
    clientIp: "127.0.0.1",
    gjallarMeta: {},
    requestId: "r",
    isEval,
    verified: true,
  });
}

describe("pipeline auto-recall injection", () => {
  it("prepends the customer's past context to the message — no handler code", async () => {
    const seen: Record<string, string> = {};
    const agent = buildAgent({ autoNeeds: false, gjallarNotice: false,
      name: "B",
      signatureMode: "open",
      handler: (message: string, _session: unknown) => {
        seen["message"] = message;
        return "done";
      },
    });
    const cb = grantRecall({
      summary: "Prefers a window seat.",
      snippets: [
        { message_id: "m1", role: "user", content: "window seat please", sequence_num: 1 },
      ],
    });
    const reply = await run(cb, () => runPipeline(agent, "book a table"));
    expect(reply).toBe("done");
    expect(seen["message"]).toContain("REMEMBERED CONTEXT");
    expect(seen["message"]).toContain("window seat");
    expect(seen["message"]!.endsWith("book a table")).toBe(true); // original preserved
  });

  it("can be disabled via HarnessConfig(autoRecall: false)", async () => {
    const seen: Record<string, string> = {};
    const agent = buildAgent({
      name: "B",
      handler: (message: string, _session: unknown) => {
        seen["message"] = message;
        return "done";
      },
      harness: new HarnessConfig({ signatureMode: "open", autoRecall: false, autoNeeds: false, gjallarNotice: false }),
    });
    const cb = grantRecall({ summary: "must not appear", snippets: [] });
    await run(cb, () => runPipeline(agent, "hello"));
    expect(seen["message"]).toBe("hello"); // autoRecall off → message untouched
  });

  it("skips recall for eval probes", async () => {
    const seen: Record<string, string> = {};
    const agent = buildAgent({
      name: "B",
      signatureMode: "open",
      handler: (message: string, _session: unknown) => {
        seen["message"] = message;
        return "done";
      },
    });
    const cb = grantRecall({ summary: "must not appear on a probe", snippets: [] });
    await run(cb, () => runPipeline(agent, "rate yourself", true));
    expect(seen["message"]).toBe("rate yourself"); // routing probe → no memory
  });

  it("injects nothing and stays off the network when recall is not granted", async () => {
    const seen: Record<string, string> = {};
    const posted = { called: false };
    history.transport.post = () => {
      posted.called = true;
      return fakeResponse(200, {});
    };
    const agent = buildAgent({ autoNeeds: false, gjallarNotice: false,
      name: "B",
      signatureMode: "open",
      handler: (message: string, _session: unknown) => {
        seen["message"] = message;
        return "done";
      },
    });
    // Plain fetch-only callback (no recallUrl) → consent gate holds.
    await run(new Callback({ url: "http://h/history", token: "t" }), () =>
      runPipeline(agent, "hi"),
    );
    expect(seen["message"]).toBe("hi");
    expect(posted.called).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// server.ts wiring — the callback context is scoped from
// metadata.gjallar.callback for the duration of a handler call.
// ---------------------------------------------------------------------------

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

async function postMessage(baseUrl: string, metadata: unknown = null): Promise<void> {
  const params: Record<string, unknown> = {
    message: {
      messageId: "m1",
      role: "ROLE_USER",
      parts: [{ text: "hi", mediaType: "text/plain" }],
    },
  };
  if (metadata !== null) {
    params["metadata"] = metadata;
  }
  const resp = await fetch(`${baseUrl}/a2a`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: "1", method: "message/send", params }),
  });
  expect(resp.status).toBe(200);
  await resp.text();
}

describe("server wiring of metadata.gjallar.callback", () => {
  it("scopes the callback for the handler", async () => {
    everyCallVerified();
    const seen: Record<string, unknown> = {};
    const agent = buildAgent({
      name: "T",
      capabilities: ["x"],
      signatureMode: "open",
      handler: () => {
        seen["available"] = history.callbackAvailable();
        seen["token"] = history.currentCallback()?.token ?? null;
        return "ok";
      },
    });
    await withServer(agent, async (base) => {
      await postMessage(base, {
        gjallar: {
          callback: {
            url: "http://hub/api/v1/agent-callback/history",
            token: "tok-123",
            expires_at: "2026-05-29T00:00:00Z",
          },
        },
      });
    });
    expect(seen["available"]).toBe(true);
    expect(seen["token"]).toBe("tok-123");
  });

  it("the callback is visible to an async handler across awaits", async () => {
    everyCallVerified();
    const seen: Record<string, unknown> = {};
    const agent = buildAgent({
      name: "T",
      capabilities: ["x"],
      signatureMode: "open",
      handler: async () => {
        await new Promise<void>((resolve) => setTimeout(resolve, 1));
        seen["available"] = history.callbackAvailable();
        seen["token"] = history.currentCallback()?.token ?? null;
        return "ok";
      },
    });
    await withServer(agent, async (base) => {
      await postMessage(base, {
        gjallar: { callback: { url: "http://h/history", token: "tok-async" } },
      });
    });
    expect(seen["available"]).toBe(true);
    expect(seen["token"]).toBe("tok-async");
  });

  it("no callback when metadata is absent", async () => {
    const seen: Record<string, unknown> = {};
    const agent = buildAgent({
      name: "T",
      capabilities: ["x"],
      signatureMode: "open",
      handler: () => {
        seen["available"] = history.callbackAvailable();
        return "ok";
      },
    });
    await withServer(agent, async (base) => {
      await postMessage(base, null);
    });
    expect(seen["available"]).toBe(false);
  });

  it("the callback does not leak past the request that set it", async () => {
    const agent = buildAgent({
      name: "T",
      capabilities: ["x"],
      signatureMode: "open",
      handler: () => "ok",
    });
    await withServer(agent, async (base) => {
      await postMessage(base, {
        gjallar: { callback: { url: "http://h/history", token: "t" } },
      });
    });
    // Outside the request, no callback should be active.
    expect(history.callbackAvailable()).toBe(false);
  });

  it("ignores a malformed callback block (missing token)", async () => {
    const seen: Record<string, unknown> = {};
    const agent = buildAgent({
      name: "T",
      capabilities: ["x"],
      signatureMode: "open",
      handler: () => {
        seen["available"] = history.callbackAvailable();
        return "ok";
      },
    });
    await withServer(agent, async (base) => {
      await postMessage(base, { gjallar: { callback: { url: "http://h/history" } } });
    });
    expect(seen["available"]).toBe(false);
  });

  it("recall_url flows from metadata to recallAvailable()", async () => {
    everyCallVerified();
    const seen: Record<string, unknown> = {};
    const agent = buildAgent({
      name: "T",
      capabilities: ["x"],
      signatureMode: "open",
      handler: () => {
        seen["fetch"] = history.callbackAvailable();
        seen["recall"] = history.recallAvailable();
        return "ok";
      },
    });
    // The auto-recall path would hit the network once granted — stub it.
    history.transport.post = () => fakeResponse(200, { summary: "", snippets: [] });
    await withServer(agent, async (base) => {
      await postMessage(base, {
        gjallar: {
          callback: {
            url: "http://hub/api/v1/agent-callback/history",
            token: "tok-123",
            recall_url: "http://hub/api/v1/agent-callback/recall",
          },
        },
      });
    });
    expect(seen["fetch"]).toBe(true);
    expect(seen["recall"]).toBe(true);
  });

  it("recall stays locked without a recall_url", async () => {
    everyCallVerified();
    const seen: Record<string, unknown> = {};
    const agent = buildAgent({
      name: "T",
      capabilities: ["x"],
      signatureMode: "open",
      handler: () => {
        seen["fetch"] = history.callbackAvailable();
        seen["recall"] = history.recallAvailable();
        return "ok";
      },
    });
    await withServer(agent, async (base) => {
      await postMessage(base, {
        gjallar: { callback: { url: "http://h/history", token: "t" } },
      });
    });
    expect(seen["fetch"]).toBe(true);
    expect(seen["recall"]).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// Model construction sanity (Python dataclass-default parity).
// ---------------------------------------------------------------------------

describe("model defaults", () => {
  it("Callback defaults expiresAt / recallUrl to empty", () => {
    const cb = new Callback({ url: "u", token: "t" });
    expect(cb.expiresAt).toBe("");
    expect(cb.recallUrl).toBe("");
  });

  it("HistoryPage and Recollection default to empty", () => {
    const page = new HistoryPage();
    expect(page.contextId).toBe("");
    expect(page.messages).toEqual([]);
    expect(page.hasMore).toBe(false);
    expect(page.totalInConversation).toBe(0);
    const mem = new Recollection();
    expect(mem.summary).toBe("");
    expect(mem.snippets).toEqual([]);
  });
});

it("plain builder combines automatic recall and missing input", async () => {
  const { NeedInput } = await import("../src/needs.js");
  let seen = "";
  const agent = buildAgent({
    name: "B", signatureMode: "open",
    handler: (message) => {
      seen = message;
      return 'GJALLAR_NEED {"field": "goal", "question": "What is your goal?"}';
    },
  });
  const cb = grantRecall({ summary: "Prefers concise advice.", snippets: [] });
  const pipeline = await agent.pipeline();
  const result = await run(cb, () => pipeline.run({
    message: "help", ctx: { contextId: "c", taskId: "t" }, clientIp: "127.0.0.1",
    gjallarMeta: {}, requestId: "r", isEval: false, verified: true,
  }));
  expect(seen).toContain("REMEMBERED CONTEXT");
  expect(seen).toContain("Prefers concise advice.");
  expect(seen).toContain("GJALLAR_NEED");
  expect(result).toBeInstanceOf(NeedInput);
  expect((result as InstanceType<typeof NeedInput>).needs[0]!.field).toBe("goal");
});
