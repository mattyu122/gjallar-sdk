/**
 * A task reaches the handler under a notice saying it comes from Gjallar
 * (owner, 2026-10-10) — the port of tests/test_gjallar_notice.py.
 *
 * The developer's agent is a chatbot of their own, and serve() is only where
 * it is plugged into the network: its model should know a message arrived
 * through Gjallar and follow the rules its developer gave it for Gjallar
 * messages. First thing the model reads, never on the probe, on by default
 * through the simple entry points and off for a hand-built GjallarAgent, like
 * autoNeeds. A developer's own wording may not carry what deployed agents
 * find in the message by its text; ../../tests/vectors/gjallar_notice.json
 * says which wordings, for both SDKs.
 */
import { readFileSync } from "node:fs";
import { once } from "node:events";
import type { AddressInfo } from "node:net";
import type http from "node:http";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GjallarAgent } from "../src/agent.js";
import { HarnessConfig } from "../src/harness/config.js";
import * as history from "../src/history.js";
import { Callback } from "../src/history.js";
import * as gjallar from "../src/index.js";
import { INSTRUCTION_BLOCK } from "../src/needs.js";
import { GJALLAR_NOTICE } from "../src/notice.js";
import { createGjallarApp } from "../src/server.js";
import { buildAgent, defineAgent, serve } from "../src/simple.js";

interface NoticeVectors {
  notice: string;
  refused: [string, string][];
  accepted: [string, string][];
}

const VECTORS: NoticeVectors = JSON.parse(
  readFileSync(new URL("../../tests/vectors/gjallar_notice.json", import.meta.url), "utf-8"),
);
const PROBE =
  "GJALLAR SELF-EVALUATION REQUEST\nRate YOUR fit.\n" +
  "<<<USER_TASK_START>>>\nbook a table for two\n<<<USER_TASK_END>>>";

const realPost = history.transport.post;

afterEach(() => {
  history.transport.post = realPost;
  vi.restoreAllMocks();
});

async function listening(server: http.Server, fn: (base: string) => Promise<void>): Promise<void> {
  if (!server.listening) await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    await fn(`http://127.0.0.1:${port}`);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

async function withServer(agent: GjallarAgent, fn: (base: string) => Promise<void>): Promise<void> {
  await listening(createGjallarApp(agent).listen(0, "127.0.0.1"), fn);
}

async function send(base: string, text: string, gjallarMeta?: Record<string, unknown>): Promise<void> {
  const body = {
    jsonrpc: "2.0",
    id: "t1",
    method: "message/send",
    params: {
      message: { messageId: "m1", role: "ROLE_USER", parts: [{ text, mediaType: "text/plain" }] },
      ...(gjallarMeta ? { metadata: { gjallar: gjallarMeta } } : {}),
    },
  };
  await fetch(`${base}/a2a`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
}

/** A handler that remembers the last message it was given. */
function recorder(): { seen: { message?: string }; handler: (message: string) => string } {
  const seen: { message?: string } = {};
  return { seen, handler: (message: string) => ((seen.message = message), "ok") };
}

/** What the handler of an agent built with `extra` receives for `text`. */
async function seenBy(extra: Record<string, unknown>, text: string, gjallarMeta?: Record<string, unknown>): Promise<string> {
  const { seen, handler } = recorder();
  const agent = buildAgent({ name: "T", autoNeeds: false, handler, ...extra });
  await withServer(agent, (base) => send(base, text, gjallarMeta));
  return seen.message ?? "";
}

describe("the notice that a task comes from Gjallar", () => {
  it("says who sent it and to follow the Gjallar rules, as the Python SDK does", () => {
    expect(GJALLAR_NOTICE).toContain("comes from Gjallar");
    expect(GJALLAR_NOTICE).toContain("Follow the Gjallar rules you have been given");
    expect(gjallar.GJALLAR_NOTICE).toBe(GJALLAR_NOTICE);
    expect(VECTORS.notice).toBe(GJALLAR_NOTICE);
  });

  it("sits above a task's message", async () => {
    expect(await seenBy({}, "hotel please")).toBe(`${GJALLAR_NOTICE}\n\nhotel please`);
  });

  it("comes first, above the recalled memory and the ask instruction", async () => {
    const { seen, handler } = recorder();
    const agent = buildAgent({ name: "T", signatureMode: "open", handler });
    history.transport.post = () => ({ statusCode: 200, json: () => ({ summary: "Prefers a window seat.", snippets: [] }) });
    const cb = new Callback({ url: "http://h/history", token: "t", recallUrl: "http://h/recall" });
    const pipeline = await agent.pipeline();
    await history.runWithCallback(cb, () =>
      pipeline.run({
        message: "book a table",
        ctx: { contextId: "c", taskId: "t" },
        clientIp: "127.0.0.1",
        gjallarMeta: {},
        requestId: "r",
        isEval: false,
        verified: true,
      }),
    );
    expect(seen.message!.startsWith(`${GJALLAR_NOTICE}\n\n[REMEMBERED CONTEXT`)).toBe(true);
    expect(seen.message).toContain("Prefers a window seat.");
    expect(seen.message!.endsWith(`\n\nbook a table\n\n${INSTRUCTION_BLOCK}`)).toBe(true);
  });

  it("takes the developer's own wording, or none", async () => {
    expect(await seenBy({ gjallarNotice: "A Gjallar request: use the Gjallar playbook." }, "hotel please")).toBe(
      "A Gjallar request: use the Gjallar playbook.\n\nhotel please",
    );
    expect(await seenBy({ gjallarNotice: false }, "hotel please")).toBe("hotel please");
  });

  it("is left to the entry point when undefined or null, like Python's None", async () => {
    expect(await seenBy({ gjallarNotice: undefined }, "hotel please")).toBe(`${GJALLAR_NOTICE}\n\nhotel please`);
    expect(await seenBy({ gjallarNotice: null }, "hotel please")).toBe(`${GJALLAR_NOTICE}\n\nhotel please`);
  });

  it("obeys a harness that switches it off", async () => {
    expect(await seenBy({ harness: new HarnessConfig({ gjallarNotice: false }) }, "hotel please")).toBe("hotel please");
  });

  it("keeps the default when a harness is passed for another setting", async () => {
    const seen = await seenBy({ harness: new HarnessConfig({ rateLimit: null }) }, "hotel please");
    expect(seen.startsWith(GJALLAR_NOTICE)).toBe(true);
  });

  it("never reaches the probe, whether flagged or recognised by its text", async () => {
    expect(await seenBy({}, PROBE, { intent: "self_evaluate" })).toBe(PROBE);
    expect(await seenBy({}, PROBE)).toBe(PROBE);
  });

  it("rides the direct message route like any accepted call", async () => {
    const { seen, handler } = recorder();
    const agent = buildAgent({ name: "T", autoNeeds: false, handler });
    await withServer(agent, async (base) => {
      await fetch(`${base}/a2a`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ message: "hotel please" }),
      });
    });
    expect(seen.message).toBe(`${GJALLAR_NOTICE}\n\nhotel please`);
  });

  it("leaves a hand-built agent as it was unless its harness asks", async () => {
    const { seen, handler } = recorder();
    const plain = new GjallarAgent({ name: "T", capabilities: [{ id: "x", name: "X" }] });
    plain.invoke(handler as never);
    await withServer(plain, (base) => send(base, "hotel please"));
    expect(seen.message).toBe("hotel please");

    const asked = new GjallarAgent({ name: "T", capabilities: [{ id: "x", name: "X" }] });
    asked.harnessConfig = new HarnessConfig({ gjallarNotice: true });
    asked.invoke(handler as never);
    await withServer(asked, (base) => send(base, "hotel please"));
    expect(seen.message).toBe(`${GJALLAR_NOTICE}\n\nhotel please`);
  });

  it("is on through defineAgent and serve too", async () => {
    const byDefine = recorder();
    const defined = defineAgent({ name: "T", brain: byDefine.handler, autoNeeds: false });
    await withServer(defined, (base) => send(base, "hotel please"));

    const byServe = recorder();
    vi.spyOn(console, "log").mockImplementation(() => {});
    const server = await serve({
      name: "T",
      handler: byServe.handler,
      autoNeeds: false,
      host: "127.0.0.1",
      port: 0,
      logLevel: "warning",
    });
    await listening(server, (base) => send(base, "hotel please"));

    expect(byDefine.seen.message).toBe(`${GJALLAR_NOTICE}\n\nhotel please`);
    expect(byServe.seen.message).toBe(`${GJALLAR_NOTICE}\n\nhotel please`);
  });

  it.each(VECTORS.refused)("refuses wording deployed agents would misread, at start: %j (%s)", (wording) => {
    expect(() => new HarnessConfig({ gjallarNotice: wording })).toThrow(/gjallarNotice/);
    expect(() => buildAgent({ name: "T", handler: (m: string) => m, gjallarNotice: wording })).toThrow(/gjallarNotice/);
  });

  it.each(VECTORS.accepted)("takes other wording as it is: %j (%s)", (wording) => {
    expect(new HarnessConfig({ gjallarNotice: wording }).gjallarNotice).toBe(wording);
  });

  it.each([1, ["a notice"]])("refuses a setting that is neither a switch nor wording: %j", (setting) => {
    expect(() => new HarnessConfig({ gjallarNotice: setting as never })).toThrow(/gjallarNotice/);
  });
});
