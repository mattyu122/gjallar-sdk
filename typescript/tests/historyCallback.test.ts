/**
 * Who may use the history and recall callback (SDK-1, 2026-12-15) — the port
 * of the first half of tests/test_history_callback.py.
 *
 * The callback Gjallar attaches to a call is a capability the network grants,
 * so only a call whose invocationProof was verified may use it. Unverified, a
 * call chose the URL the agent POSTed its bearer token to and what its model
 * read as "remembered context". ../../tests/vectors/history_callback.json
 * holds the rule for both SDKs; the calls through the server, with real signed
 * proofs, are in server.test.ts.
 */
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { HarnessConfig } from "../src/harness/config.js";
import * as history from "../src/history.js";
import { Callback } from "../src/history.js";
import { runFetchTool } from "../src/historyTool.js";
import { buildAgent } from "../src/simple.js";

interface Case {
  name: string;
  verified: boolean;
  expect: {
    callback_available: boolean;
    recall_available: boolean;
    requests: string[];
    remembered_in_message: boolean;
    history_tool_status: string;
    history_tool_code?: string;
  };
}

const VEC = JSON.parse(
  readFileSync(new URL("../../tests/vectors/history_callback.json", import.meta.url), "utf-8"),
) as {
  callback: { url: string; token: string; recall_url: string };
  history_body: unknown;
  recall_body: unknown;
  cases: Case[];
};
const CALLBACK = VEC.callback;

const realPost = history.transport.post;

afterEach(() => {
  history.transport.post = realPost;
  vi.restoreAllMocks();
});

/** What the callback's URLs answer; the names of the requests made, in order. */
function hub(): string[] {
  const requests: string[] = [];
  history.transport.post = (url) => {
    if (url === CALLBACK.recall_url) {
      requests.push("recall");
      return { statusCode: 200, json: () => VEC.recall_body };
    }
    expect(url).toBe(CALLBACK.url);
    requests.push("history");
    return { statusCode: 200, json: () => VEC.history_body };
  };
  return requests;
}

describe("the callback is used only on a verified call", () => {
  for (const c of VEC.cases) {
    it(c.name, async () => {
      const requests = hub();
      const seen: Record<string, any> = {};
      const agent = buildAgent({
        name: "B",
        harness: new HarnessConfig({ signatureMode: "open", autoNeeds: false, gjallarNotice: false }),
        handler: async (message: string) => {
          seen["message"] = message;
          seen["callbackAvailable"] = history.callbackAvailable();
          seen["recallAvailable"] = history.recallAvailable();
          seen["tool"] = await runFetchTool({});
          return "done";
        },
      });
      const callback = new Callback({ url: CALLBACK.url, token: CALLBACK.token, recallUrl: CALLBACK.recall_url });
      const pipeline = await agent.pipeline();
      let outside = false;
      await history.runWithCallback(callback, async () => {
        await pipeline.run({
          message: "book a table",
          ctx: { contextId: "c", taskId: "t" },
          clientIp: "127.0.0.1",
          gjallarMeta: {},
          requestId: "r",
          isEval: false,
          verified: c.verified,
        });
        outside = history.callbackAvailable();
      });
      const want = c.expect;
      expect(seen["callbackAvailable"]).toBe(want.callback_available);
      expect(seen["recallAvailable"]).toBe(want.recall_available);
      expect(requests).toEqual(want.requests);
      expect(String(seen["message"]).includes("REMEMBERED CONTEXT")).toBe(want.remembered_in_message);
      expect(seen["tool"].status).toBe(want.history_tool_status);
      expect(seen["tool"].code).toBe(want.history_tool_code);
      // The handler's view of the callback was withdrawn, not the one the server bound.
      expect(outside).toBe(true);
    });
  }
});

it("says once why a callback was ignored, and what to set", () => {
  const said = vi.spyOn(console, "warn").mockImplementation(() => {});
  history.resetCallbackNotice();
  history.runWithCallback(new Callback({ url: CALLBACK.url, token: "t" }), () => {
    history.runOnlyOnAVerifiedCall(false, () => undefined);
    history.runOnlyOnAVerifiedCall(false, () => undefined);
  });
  expect(said).toHaveBeenCalledTimes(1);
  expect(String(said.mock.calls[0])).toContain("GJALLAR_PUBLIC_URL");
  expect(String(said.mock.calls[0])).toContain("signature mode open");
  // The card URL is what an operator registers with, and it derives another DID.
  expect(String(said.mock.calls[0])).toContain("base URL, not its card URL");
});

describe("what the callback may answer", () => {
  it("has room for the largest page the network sends: 500 messages of 8,000 characters", () => {
    expect(history.callbackLimits.maxBodyBytes).toBe(16 * 1024 * 1024);
  });

  /** A local server standing in for the callback; `answer` writes its reply. */
  async function serving(
    answer: (res: import("node:http").ServerResponse, hits: string[]) => void,
    fn: (url: string, hits: string[]) => Promise<void>,
  ): Promise<void> {
    const hits: string[] = [];
    const server = createServer((req, res) => {
      hits.push(req.url ?? "");
      req.resume();
      answer(res, hits);
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const { port } = server.address() as AddressInfo;
    try {
      await fn(`http://127.0.0.1:${port}`, hits);
    } finally {
      server.closeAllConnections();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  }

  const pull = (url: string) =>
    history.runWithCallback(new Callback({ url: `${url}/history`, token: "t", recallUrl: `${url}/recall` }), () =>
      history.fetch(),
    );

  it("does not follow a redirect", async () => {
    await serving(
      (res) => {
        res.writeHead(302, { location: "/internal" });
        res.end();
      },
      async (url, hits) => {
        await expect(pull(url)).rejects.toThrow(/HTTP 302/);
        expect(hits).toEqual(["/history"]);
      },
    );
  });

  it("refuses a body over the cap, and reads one at it", async () => {
    const small = JSON.stringify(VEC.history_body);
    const realCap = history.callbackLimits.maxBodyBytes;
    history.callbackLimits.maxBodyBytes = small.length;
    onTestFinished(() => {
      history.callbackLimits.maxBodyBytes = realCap;
    });
    await serving(
      (res, hits) => {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(hits.length === 1 ? small : small + " ");
      },
      async (url) => {
        expect((await pull(url)).totalInConversation).toBe(2);
        await expect(pull(url)).rejects.toThrow(history.CallbackBodyTooLarge);
      },
    );
  });
});
