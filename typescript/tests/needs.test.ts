/**
 * An agent says what it needs; the SDK carries it, bounded, and brings the
 * answer back. Mirrors tests/test_needs.py.
 */

import { once } from "node:events";
import type { AddressInfo } from "node:net";
import { describe, expect, it } from "vitest";

import { GjallarAgent } from "../src/agent.js";
import { TASK_STATE_INPUT_REQUIRED } from "../src/a2aWire.js";
import { answerFor } from "../src/models.js";
import type { AgentContext } from "../src/models.js";
import { MAX_NEEDS, NeedInput, needInput, needInputTool, parseAnswers, takeRecorded } from "../src/needs.js";
import { createGjallarApp } from "../src/server.js";

describe("building a need", () => {
  it("one need with its options", () => {
    const need = needInput("city", "Which city?", { kind: "choice", options: ["Tokyo", "Osaka"] });
    expect(need.question).toBe("Which city?");
    expect(need.asWire()).toEqual([
      { field: "city", question: "Which city?", kind: "choice", options: ["Tokyo", "Osaka"], required: true, allow_free_text: true },
    ]);
    expect(String(need)).toBe("Which city?");
  });

  it("also adds without mutating", () => {
    const one = needInput("city", "Which city?");
    const two = one.also("check_in", "When?", { required: false });
    expect(one.needs.map((n) => n.field)).toEqual(["city"]);
    expect(two.needs.map((n) => n.field)).toEqual(["city", "check_in"]);
    expect(two.question).toBe("Which city?");
  });

  it("a malformed need fails in the agent's tests, not on the wire", () => {
    expect(() => needInput("Bad Field", "?")).toThrow(/must match/);
    expect(() => needInput("city", "   ")).toThrow(/needs a question/);
    expect(() => needInput("city", "?", { kind: "guess" as never })).toThrow(/kind/);
    expect(() => needInput("ok", "Book?", { kind: "confirm", options: ["Yes"] })).toThrow(/exactly two/);
    expect(() => needInput("ok", "?", { options: ["0", "1", "2", "3", "4", "5", "6"] })).toThrow(/at most 6/);
    // Seven as given, one of them blank: refused as given, never trimmed to six.
    expect(() => needInput("ok", "?", { options: ["0", "1", "2", "3", "4", "5", ""] })).toThrow(/at most 6/);
  });

  it("text is cleaned and bounded", () => {
    const need = needInput("city", "Which\u0000 city?​ " + "x".repeat(300), { options: ["A\u0007", "b".repeat(100), ""] });
    expect(need.needs[0]!.question.startsWith("Which city? x")).toBe(true);
    expect(need.needs[0]!.question).toHaveLength(200);
    expect(need.needs[0]!.options).toEqual(["A", "b".repeat(60)]);
  });

  it("the cut is by code point, so a question never ends inside an emoji", () => {
    const need = needInput("city", "x".repeat(199) + "😀");
    expect(need.needs[0]!.question.endsWith("😀")).toBe(true);
    expect(Array.from(need.needs[0]!.question)).toHaveLength(200);
  });

  it("at most five, and each field once", () => {
    let needs = needInput("f0", "q");
    for (let i = 1; i < MAX_NEEDS; i++) needs = needs.also(`f${i}`, "q");
    expect(() => needs.also("f9", "q")).toThrow(/at most 5/);
    expect(() => needInput("city", "q").also("city", "again?")).toThrow(/each field once/);
  });
});

describe("answers coming back", () => {
  it("are parsed, bounded and read from the context", () => {
    const answers = parseAnswers({
      answers: {
        city: { value: "Tokyo", source: "user_confirmed" },
        timezone: { value: "Asia/Hong_Kong", source: "request" },
        "Bad Key": { value: "x", source: "request" },
        guess: { value: "x", source: "model" },
        empty: { value: "", source: "request" },
      },
    });
    expect(answers).toEqual({
      city: { value: "Tokyo", source: "user_confirmed" },
      timezone: { value: "Asia/Hong_Kong", source: "request" },
    });
    const ctx: AgentContext = { contextId: "c", taskId: "t", answers };
    expect(answerFor(ctx, "city")).toBe("Tokyo");
    expect(answerFor(ctx, "nope")).toBeNull();
    expect(parseAnswers({})).toEqual({});
    expect(parseAnswers(null)).toEqual({});
  });
});

// -- through the server ------------------------------------------------------

function agentWith(handler: (message: string, ctx: AgentContext) => unknown): GjallarAgent {
  const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x", name: "X" }] });
  agent.invoke(handler as never);
  return agent;
}

async function withServer(agent: GjallarAgent, fn: (base: string) => Promise<void>): Promise<void> {
  const server = createGjallarApp(agent).listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    await fn(`http://127.0.0.1:${port}`);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

async function send(base: string, text: string, opts: { taskId?: string; gjallar?: Record<string, unknown>; direct?: boolean } = {}) {
  const body = opts.direct
    ? { message: text, task_id: opts.taskId }
    : {
        jsonrpc: "2.0",
        id: "t1",
        method: "message/send",
        params: {
          message: { messageId: "m1", role: "ROLE_USER", parts: [{ text, mediaType: "text/plain" }], ...(opts.taskId ? { taskId: opts.taskId } : {}) },
          ...(opts.gjallar ? { metadata: { gjallar: opts.gjallar } } : {}),
        },
      };
  const resp = await fetch(`${base}/a2a`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  return { status: resp.status, json: (await resp.json()) as Record<string, any> };
}

describe("on the wire", () => {
  it("a need is an input-required task with the question in both places", async () => {
    await withServer(agentWith(() => needInput("city", "Which city?", { kind: "choice", options: ["Tokyo", "Osaka"] })), async (base) => {
      const r = await send(base, "hotel please", { taskId: "task-1" });
      expect(r.status).toBe(200);
      const result = r.json["result"];
      expect(result["status"]["state"]).toBe(TASK_STATE_INPUT_REQUIRED);
      expect(result["status"]["message"]["parts"][0]["text"]).toBe("Which city?");
      expect(result["artifacts"][0]["parts"][0]["text"]).toBe("Which city?");
      expect(result["metadata"]["gjallar"]["needs"][0]["options"]).toEqual(["Tokyo", "Osaka"]);
      expect(result["taskId"]).toBe("task-1");
    });
  });

  it("the answers reach the handler on the continuation", async () => {
    const seen: Record<string, unknown> = {};
    const agent = agentWith((_m, ctx) => {
      seen["city"] = answerFor(ctx, "city");
      seen["source"] = ctx.answers?.["city"]?.source;
      return `Hotels in ${answerFor(ctx, "city")}`;
    });
    await withServer(agent, async (base) => {
      const r = await send(base, "[ANSWERS]\ncity: Tokyo\n[END]\n\nhotel", {
        taskId: "task-1",
        gjallar: { answers: { city: { value: "Tokyo", source: "user_confirmed" } } },
      });
      expect(r.json["result"]["status"]["state"]).toBe("TASK_STATE_COMPLETED");
      expect(seen).toEqual({ city: "Tokyo", source: "user_confirmed" });
    });
  });

  it("the tool form records a need the model then talks past", async () => {
    const ask = needInputTool();
    const agent = agentWith(() => {
      expect(ask("city", "Which city?", ["Tokyo"])).toMatch(/Recorded/);
      return "Sure, I will look that up for you.";
    });
    await withServer(agent, async (base) => {
      const result = (await send(base, "hotel")).json["result"];
      expect(result["status"]["state"]).toBe(TASK_STATE_INPUT_REQUIRED);
      expect(result["metadata"]["gjallar"]["needs"]).toEqual([
        { field: "city", question: "Which city?", kind: "choice", options: ["Tokyo"], required: true, allow_free_text: true },
      ]);
    });
  });

  it("the tool form keeps the first question for a field asked twice", async () => {
    const ask = needInputTool();
    const agent = agentWith(() => {
      expect(ask("city", "Which city?")).toMatch(/^Recorded\./);
      expect(ask("city", "City please?")).toMatch(/first question for that detail stands/);
      return "ok";
    });
    await withServer(agent, async (base) => {
      const result = (await send(base, "hotel")).json["result"];
      expect(result["status"]["state"]).toBe(TASK_STATE_INPUT_REQUIRED);
      const questions = (result["metadata"]["gjallar"]["needs"] as { question: string }[]).map((n) => n.question);
      expect(questions).toEqual(["Which city?"]);
    });
  });

  it("the tool form outside an invocation, and a bad call, answer in words", async () => {
    const ask = needInputTool();
    expect(ask("city", "Which city?")).toMatch(/Not inside an invocation/);
    expect(takeRecorded()).toBeNull();
    const agent = agentWith(() => {
      expect(ask("Bad Field", "?")).toMatch(/must match/);
      return "plain reply";
    });
    await withServer(agent, async (base) => {
      expect((await send(base, "hi")).json["result"]["status"]["state"]).toBe("TASK_STATE_COMPLETED");
    });
  });

  it("the direct shape says the state and the needs", async () => {
    await withServer(agentWith(() => needInput("city", "Which city?")), async (base) => {
      const r = await send(base, "hotel", { direct: true, taskId: "task-9" });
      expect(r.json["response"]).toBe("Which city?");
      expect(r.json["state"]).toBe(TASK_STATE_INPUT_REQUIRED);
      expect(r.json["needs"][0]["field"]).toBe("city");
      expect(r.json["taskId"]).toBe("task-9");
    });
  });

  it("a plain reply is untouched", async () => {
    await withServer(agentWith(() => "echo"), async (base) => {
      const result = (await send(base, "hi")).json["result"];
      expect(result["status"]).toEqual({ state: "TASK_STATE_COMPLETED" });
      expect(result["metadata"]).toBeUndefined();
      expect(NeedInput).toBeTypeOf("function");
    });
  });
});

// -- zero config: the tool defined once, and the text protocol --------------

import { INSTRUCTION_BLOCK, needInputFromToolCall, needsFromToolCalls, parseMarked, withInstruction } from "../src/needs.js";
import { buildAgent } from "../src/simple.js";
import { needInputToolSpec, recallTool } from "../src/toolFormats.js";

describe("the tool defined once", () => {
  it("a tool call becomes a need", () => {
    const need = needInputFromToolCall('{"field": "city", "question": "Which city?", "options": ["Tokyo"]}');
    expect(need.asWire()).toEqual([
      { field: "city", question: "Which city?", kind: "choice", options: ["Tokyo"], required: true, allow_free_text: true },
    ]);
    expect(needInputFromToolCall({ field: "when", question: "When?" }).needs[0]!.kind).toBe("value");
    for (const bad of ["not json", "[]", { field: "Bad", question: "?" }, { field: "city" }]) {
      expect(() => needInputFromToolCall(bad)).toThrow();
    }
  });

  it("a call nested past the decoder's limit is skipped", () => {
    // Past the depth Python's json.loads gives up at, it is not JSON in either
    // package: a malformed call, and the good one still counts.
    const deep = "[".repeat(1_000_000) + "]".repeat(1_000_000);
    expect(() => needInputFromToolCall(deep)).toThrow(/arguments are not JSON/);
    const asked = needsFromToolCalls([deep, '{"field": "city", "question": "Which city?"}']);
    expect(asked?.needs.map((n) => n.field)).toEqual(["city"]);
  });

  it("the tool spec in every envelope, and the recall tool untouched", () => {
    expect(needInputToolSpec("anthropic")["name"]).toBe("ask_for_detail");
    expect((needInputToolSpec("deepseek")["function"] as Record<string, unknown>)["name"]).toBe("ask_for_detail");
    expect(((needInputToolSpec("bedrock")["toolSpec"] as Record<string, unknown>)["name"])).toBe("ask_for_detail");
    expect(recallTool("anthropic")["name"]).toBe("recall_past_conversations");
  });
});

describe("the text protocol", () => {
  it("a marker line is a need and prose around it is not", () => {
    const reply =
      "Happy to help.\n" +
      'GJALLAR_NEED {"field": "city", "question": "Which city?", "options": ["Tokyo", "Osaka"]}\n' +
      '  GJALLAR_NEED {"field": "check_in", "question": "When?"}\n' +
      'GJALLAR_NEED {"field": "city", "question": "again?"}\n' +
      "GJALLAR_NEED not json at all\n";
    const found = parseMarked(reply)!;
    expect(found.needs.map((n) => n.field)).toEqual(["city", "check_in"]);
    expect(found.needs[0]!.options).toEqual(["Tokyo", "Osaka"]);
    expect(parseMarked("Which city would you like?")).toBeNull();
    expect(parseMarked("")).toBeNull();
  });

  it("the instruction follows the customer's message", () => {
    const text = withInstruction("hotel please");
    expect(text.startsWith("hotel please\n\n[GJALLAR]")).toBe(true);
    expect(text.endsWith(INSTRUCTION_BLOCK)).toBe(true);
  });

  it("switched on, the harness asks and reads the marker; off by default it does neither", async () => {
    const seen: Record<string, string> = {};
    const on = buildAgent({
      name: "T",
      capabilities: [{ id: "x", name: "X" }],
      autoNeeds: true,
      handler: (message: string) => {
        seen["on"] = message;
        return 'Sure!\nGJALLAR_NEED {"field": "city", "question": "Which city?", "options": ["Tokyo"]}';
      },
    });
    await withServer(on, async (base) => {
      const result = (await send(base, "hotel please")).json["result"];
      expect(seen["on"]!.startsWith("hotel please\n\n[GJALLAR]")).toBe(true);
      expect(result["status"]["state"]).toBe(TASK_STATE_INPUT_REQUIRED);
      expect(result["metadata"]["gjallar"]["needs"][0]["field"]).toBe("city");
    });

    const off = agentWith((message) => {
      seen["off"] = message;
      return 'GJALLAR_NEED {"field": "city", "question": "Which city?"}';
    });
    await withServer(off, async (base) => {
      const result = (await send(base, "hotel")).json["result"];
      expect(seen["off"]).toBe("hotel");
      expect(result["status"]["state"]).toBe("TASK_STATE_COMPLETED");
    });
  });

  it("an eval probe is never asked for anything", async () => {
    const seen: Record<string, string> = {};
    const agent = buildAgent({
      name: "T",
      capabilities: [{ id: "x", name: "X" }],
      autoNeeds: true,
      handler: (message: string) => {
        seen["message"] = message;
        return '{"confidence": 0.5}';
      },
    });
    await withServer(agent, async (base) => {
      const r = await send(base, "rate your fit", { gjallar: { intent: "self_evaluate" } });
      expect(seen["message"]).not.toContain("[GJALLAR]");
      expect(r.json["result"]["status"]["state"]).toBe("TASK_STATE_COMPLETED");
    });
  });
});
