/** Invalid agent tool parameters never masquerade as completed tasks. */
import { once } from "node:events";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GjallarAgent } from "../src/agent.js";
import { TASK_STATE_INPUT_REQUIRED } from "../src/a2aWire.js";
import { HarnessConfig } from "../src/harness/config.js";
import { TaskHealthMonitor } from "../src/harness/taskHealth.js";
import { logger } from "../src/logger.js";
import { NEED_MARKER, NeedInput, needInput, needInputTool } from "../src/needs.js";
import { createGjallarApp } from "../src/server.js";

const SECRET = "private_customer_secret_" + "x".repeat(3000);

afterEach(() => vi.restoreAllMocks());

async function withAgent(
  handler: () => string | NeedInput,
  run: (base: string) => Promise<void>,
): Promise<void> {
  const agent = new GjallarAgent({ name: "Validation", capabilities: [{ id: "test", name: "Test" }] });
  agent.harnessConfig = new HarnessConfig({ rateLimit: null, autoNeeds: true });
  agent.invoke(handler);
  const server = createGjallarApp(agent).listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    await run(`http://127.0.0.1:${(server.address() as AddressInfo).port}`);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

async function send(base: string, method = "SendMessage", direct = false) {
  const body = direct ? { message: "hotel" } : {
    jsonrpc: "2.0", id: "test-1", method,
    params: { message: { messageId: "request-1", role: "ROLE_USER", parts: [{ text: "hotel" }] } },
  };
  const response = await fetch(`${base}/a2a`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return { status: response.status, body: await response.json() as Record<string, any> };
}

describe("invalid need parameter failure flow", () => {
  it.each(["SendMessage", "message/send"])("classifies %s failures without raw data or stack", async (method) => {
    const warning = vi.spyOn(logger, "warning");
    const stack = vi.spyOn(logger, "exception");
    await withAgent(() => needInput(SECRET, "Which city?"), async (base) => {
      const { status, body } = await send(base, method);
      expect(status).toBe(200);
      expect(body.result).toBeUndefined();
      expect(body.error.code).toBe(-32000);
      expect(body.error.data).toMatchObject({ reason: "invalid_need_input", parameter: "field" });
      expect(body.error.data.fix).toBeTruthy();
      expect(body.error.data.request_id).toBeTruthy();
      expect(JSON.stringify(body).length).toBeLessThan(1000);
      expect(JSON.stringify(body)).not.toContain(SECRET);
      expect(JSON.stringify(warning.mock.calls)).not.toContain(SECRET);
      expect(stack).not.toHaveBeenCalled();
    });
  });

  it("classifies direct HTTP errors with status 500", async () => {
    await withAgent(() => needInput(SECRET, "Which city?"), async (base) => {
      const { status, body } = await send(base, "SendMessage", true);
      expect(status).toBe(500);
      expect(body).toMatchObject({ reason: "invalid_need_input", parameter: "field" });
      expect(JSON.stringify(body)).not.toContain(SECRET);
    });
  });

  it("ignored callable errors cannot complete and count as task failures", async () => {
    const tool = needInputTool();
    const failed = vi.spyOn(TaskHealthMonitor.prototype, "failed");
    const succeeded = vi.spyOn(TaskHealthMonitor.prototype, "succeeded");
    await withAgent(() => {
      tool(SECRET, "Which city?");
      return "Everything is done.";
    }, async (base) => {
      const { body } = await send(base);
      expect(body.error.data.reason).toBe("invalid_need_input");
      expect(body.result).toBeUndefined();
      expect(failed).toHaveBeenCalledOnce();
      expect(succeeded).not.toHaveBeenCalled();
    });
  });

  it("a corrected callable retry records only the valid question", async () => {
    const tool = needInputTool();
    await withAgent(() => {
      const error = tool(SECRET, "Which city?");
      expect(error).toContain("invalid_need_input");
      expect(error).not.toContain(SECRET);
      tool("city", "Which city?");
      return "Wait for the answer.";
    }, async (base) => {
      const { body } = await send(base);
      expect(body.result.task.status.state).toBe(TASK_STATE_INPUT_REQUIRED);
      expect(body.result.task.metadata.gjallar.needs.map((n: { field: string }) => n.field)).toEqual(["city"]);
    });
  });

  it("a stale returned need cannot clear an ignored invalid call", async () => {
    const tool = needInputTool();
    await withAgent(() => {
      const earlier = needInput("old", "Old question?");
      tool(SECRET, "Which city?");
      return earlier;
    }, async (base) => {
      expect((await send(base)).body.error.data.reason).toBe("invalid_need_input");
    });
  });

  it("a newly returned corrected need repairs without the old recorded batch", async () => {
    const tool = needInputTool();
    await withAgent(() => {
      tool("old", "Old question?");
      tool(SECRET, "Which city?");
      return needInput("city", "Which city?");
    }, async (base) => {
      const { body } = await send(base);
      expect(body.result.task.metadata.gjallar.needs.map((n: { field: string }) => n.field)).toEqual(["city"]);
    });
  });

  it("validating an unused helper does not repair an error", async () => {
    const tool = needInputTool();
    await withAgent(() => {
      tool(SECRET, "Which city?");
      needInput("city", "Which city?");
      return "Done.";
    }, async (base) => {
      expect((await send(base)).body.error.data.reason).toBe("invalid_need_input");
    });
  });

  it.each([
    (tool: (...args: unknown[]) => string) => tool("city"),
    (tool: (...args: unknown[]) => string) => tool("city", "Which city?", [], "extra"),
  ])("caught missing or extra callable arguments cannot complete", async (call) => {
    const tool = needInputTool();
    await withAgent(() => {
      try { call(tool as (...args: unknown[]) => string); } catch { /* Handler ignored error. */ }
      return "Done.";
    }, async (base) => {
      expect((await send(base)).body.error.data.reason).toBe("invalid_need_input");
    });
  });

  it("a failed invocation's record cannot contaminate the next request", async () => {
    const tool = needInputTool();
    let calls = 0;
    await withAgent(() => {
      calls += 1;
      if (calls === 1) {
        tool(SECRET, "Which city?");
        return "Done.";
      }
      return "Valid next response.";
    }, async (base) => {
      expect((await send(base)).body.error.data.reason).toBe("invalid_need_input");
      expect((await send(base)).body.result.task.status.state).toBe("TASK_STATE_COMPLETED");
    });
  });

  it.each([
    NEED_MARKER + '{"field":"city","question":"Which city?"}\n' + NEED_MARKER + '{"field":null,"question":"When?"}',
    NEED_MARKER + "{not-json}",
  ])("invalid markers cannot become partial questions or completed replies", async (reply) => {
    await withAgent(() => reply, async (base) => {
      const { body } = await send(base);
      expect(body.error.data.reason).toBe("invalid_need_input");
      expect(body.result).toBeUndefined();
    });
  });

  it("a malformed marker cannot hide behind a valid recorded callable", async () => {
    const tool = needInputTool();
    await withAgent(() => {
      tool("city", "Which city?");
      return NEED_MARKER + "{not-json}";
    }, async (base) => {
      expect((await send(base)).body.error.data.reason).toBe("invalid_need_input");
    });
  });
});
