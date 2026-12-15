/**
 * An agent says what it needs; the SDK carries it, bounded, and brings the
 * answer back. Mirrors tests/test_needs.py.
 */

import { readFileSync } from "node:fs";
import { once } from "node:events";
import type { AddressInfo } from "node:net";
import { describe, expect, it } from "vitest";

import { GjallarAgent } from "../src/agent.js";
import { TASK_STATE_INPUT_REQUIRED } from "../src/a2aWire.js";
import { answerFor, answerValuesFor } from "../src/models.js";
import type { AgentContext } from "../src/models.js";
import { MAX_NEEDS, Need, NeedInput, NeedInputValidationError, needInput, needInputTool, parseAnswers, takeRecorded, needsFromToolCalls } from "../src/needs.js";
import { GJALLAR_NOTICE } from "../src/notice.js";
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
    expect(() => needInput("Bad Field", "?")).toThrow(/invalid_format/);
    expect(() => needInput("city", "   ")).toThrow(/nonblank_required/);
    expect(() => needInput("city", "?", { kind: "guess" as never })).toThrow(/kind/);
    expect(() => needInput("ok", "Book?", { kind: "confirm", options: ["Yes"] })).toThrow(/confirm_requires_two/);
    expect(() => needInput("ok", "?", { options: ["0", "1", "2", "3", "4", "5", "6"] })).toThrow(/too_many/);
    // Seven as given, one of them blank: refused as given, never trimmed to six.
    expect(() => needInput("ok", "?", { options: ["0", "1", "2", "3", "4", "5", ""] })).toThrow(/too_many/);
  });

  it("invalid text is rejected without cleaning or truncating", () => {
    for (const question of ["x".repeat(201), "Which\u0000 city?", "Which\ncity?", "Which​ city?"]) {
      expect(() => needInput("city", question)).toThrow();
    }
    for (const options of [["b".repeat(61)], [""], ["A\u0007"]]) {
      expect(() => needInput("city", "Where?", { kind: "choice", options })).toThrow();
    }
  });

  it("the cut is by code point, so a question never ends inside an emoji", () => {
    const need = needInput("city", "x".repeat(199) + "😀");
    expect(need.needs[0]!.question.endsWith("😀")).toBe(true);
    expect(Array.from(need.needs[0]!.question)).toHaveLength(200);
  });

  it("a choice may let the customer pick several", () => {
    const need = needInput("cuisines", "Which cuisines?", { kind: "choice", options: ["Thai", "Sushi"], multiple: true });
    expect(need.asWire()[0]!["multiple"]).toBe(true);
    // A single pick is on the wire as before.
    expect(needInput("city", "Which city?").asWire()[0]).not.toHaveProperty("multiple");
    const two = needInput("city", "Which city?").also("days", "Which days?", { kind: "choice", options: ["Mon", "Tue"], multiple: true });
    expect(two.needs.map((n) => n.multiple)).toEqual([false, true]);
  });

  it.each([
    { kind: "value", multiple: true },
    { kind: "confirm", options: ["Yes", "No"], multiple: true },
    { kind: "choice", options: ["A", "B"], multiple: "yes" },
    { kind: "choice", options: ["A", "B"], multiple: 1 },
  ])("several picks only on a choice, and only as a boolean (%o)", (init) => {
    expect(() => needInput("pick", "Which?", init as never)).toThrow(/multiple/);
  });

  it("at most five, and each field once", () => {
    let needs = needInput("f0", "q");
    for (let i = 1; i < MAX_NEEDS; i++) needs = needs.also(`f${i}`, "q");
    expect(() => needs.also("f9", "q")).toThrow(/too_many/);
    expect(() => needInput("city", "q").also("city", "again?")).toThrow(/distinct_required/);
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
      city: { value: "Tokyo", values: ["Tokyo"], source: "user_confirmed" },
      timezone: { value: "Asia/Hong_Kong", values: ["Asia/Hong_Kong"], source: "request" },
    });
    const ctx: AgentContext = { contextId: "c", taskId: "t", answers };
    expect(answerFor(ctx, "city")).toBe("Tokyo");
    expect(answerFor(ctx, "nope")).toBeNull();
    expect(parseAnswers({})).toEqual({});
    expect(parseAnswers(null)).toEqual({});
  });

  it("several picks come back as values, and one answer as one pick", () => {
    const answers = parseAnswers({
      answers: {
        cuisines: { value: "Thai, Sushi", values: ["Thai", "Sushi"], source: "user_confirmed" },
        city: { value: "Tokyo", source: "user_confirmed" },
      },
    });
    const ctx: AgentContext = { contextId: "c", taskId: "t", answers };
    expect(answerFor(ctx, "cuisines")).toBe("Thai, Sushi");
    expect(answerValuesFor(ctx, "cuisines")).toEqual(["Thai", "Sushi"]);
    expect(Object.isFrozen(answers["cuisines"]!.values)).toBe(true);
    // An older Gjallar's answer is one pick.
    expect(answerValuesFor(ctx, "city")).toEqual(["Tokyo"]);
    expect(answerValuesFor(ctx, "nope")).toBeNull();
  });

  it("an answer built by hand has its value as its one pick", () => {
    const ctx: AgentContext = {
      contextId: "c",
      taskId: "t",
      answers: {
        city: { value: "Tokyo", source: "user_confirmed" },
        listed: { value: "Thai, Sushi", values: ["Thai", "Sushi"], source: "user_confirmed" },
        emptied: { value: "Tokyo", values: [], source: "user_confirmed" },
        none: { value: "", source: "request" },
      },
    };
    expect(answerValuesFor(ctx, "city")).toEqual(["Tokyo"]);
    expect(answerValuesFor(ctx, "listed")).toEqual(["Thai", "Sushi"]);
    expect(answerValuesFor(ctx, "emptied")).toEqual(["Tokyo"]);
    expect(answerValuesFor(ctx, "none")).toEqual([]);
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

  it("a multi-choice need and its picks cross the wire", async () => {
    const seen: Record<string, unknown> = {};
    const agent = agentWith((_m, ctx) => {
      const picks = answerValuesFor(ctx, "cuisines");
      if (picks === null) {
        return needInput("cuisines", "Which cuisines?", { kind: "choice", options: ["Thai", "Sushi", "Pizza"], multiple: true });
      }
      seen["picks"] = picks;
      return "ok";
    });
    await withServer(agent, async (base) => {
      const asked = (await send(base, "dinner", { taskId: "task-1" })).json["result"];
      const answered = (await send(base, "[ANSWERS]\ncuisines: Thai, Sushi\n[END]\n\ndinner", {
        taskId: "task-1",
        gjallar: { answers: { cuisines: { value: "Thai, Sushi", values: ["Thai", "Sushi"], source: "user_confirmed" } } },
      })).json["result"];
      expect(asked["metadata"]["gjallar"]["needs"][0]["multiple"]).toBe(true);
      expect(answered["status"]["state"]).toBe("TASK_STATE_COMPLETED");
      expect(seen["picks"]).toEqual(["Thai", "Sushi"]);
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
      expect(ask("Bad Field", "?")).toMatch(/invalid_format/);
      return "plain reply";
    });
    await withServer(agent, async (base) => {
      expect((await send(base, "hi")).json["error"]["data"]["reason"]).toBe("invalid_need_input");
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

  it("invalid arguments fail the whole batch", () => {
    const deep = "[".repeat(100) + "]".repeat(100);
    expect(() => needInputFromToolCall(deep)).toThrow(/too_deep/);
    expect(() => needsFromToolCalls([deep, { field: "city", question: "Where?" }])).toThrow();
  });

  it("the tool spec in every envelope, and the recall tool untouched", () => {
    expect(needInputToolSpec("anthropic")["name"]).toBe("ask_for_detail");
    expect((needInputToolSpec("deepseek")["function"] as Record<string, unknown>)["name"]).toBe("ask_for_detail");
    expect(((needInputToolSpec("bedrock")["toolSpec"] as Record<string, unknown>)["name"])).toBe("ask_for_detail");
    expect(recallTool("anthropic")["name"]).toBe("recall_past_conversations");
  });
});

describe("reading a marker: the lines both SDKs cut", () => {
  const MARKERS = JSON.parse(
    readFileSync(new URL("../../tests/vectors/need_marker.json", import.meta.url), "utf-8"),
  ) as { cases: { why: string; reply: string; needs: [string, string][] | null | "invalid" }[] };

  it.each(MARKERS.cases)("$why", (c) => {
    if (c.needs === "invalid") {
      expect(() => parseMarked(c.reply)).toThrow(NeedInputValidationError);
      return;
    }
    const found = parseMarked(c.reply);
    if (c.needs === null) expect(found).toBeNull();
    else expect(found!.needs.map((n) => [n.field, n.question])).toEqual(c.needs);
  });
});

describe("the SDK's own instruction block is not the agent's request", () => {
  const ECHOES = JSON.parse(
    readFileSync(new URL("../../tests/vectors/need_marker.json", import.meta.url), "utf-8"),
  ) as { echoes: { why: string; reply: string; needs: [string, string][] | null | "invalid"; visible: string | null }[] };

  it.each(ECHOES.echoes)("$why", async (c) => {
    const reply = c.reply.replace("{INSTRUCTION_BLOCK}", INSTRUCTION_BLOCK);
    const agent = buildAgent({ name: "Echo", capabilities: [{ id: "x", name: "X" }], handler: () => reply });
    await withServer(agent, async (base) => {
      const body = (await send(base, "hi")).json;
      if (c.needs === "invalid") {
        expect(body["error"]["code"]).toBe(-32000);
        expect(body["error"]["data"]["reason"]).toBe("invalid_need_input");
      } else if (c.needs === null) {
        expect(body["result"]["status"]["state"]).toBe("TASK_STATE_COMPLETED");
        expect(body["result"]["artifacts"][0]["parts"][0]["text"]).toBe(c.visible);
      } else {
        expect(body["result"]["status"]["state"]).toBe(TASK_STATE_INPUT_REQUIRED);
      }
    });
  });

  it("an echoing agent answers the direct form too", async () => {
    const agent = buildAgent({
      name: "Echo",
      capabilities: [{ id: "x", name: "X" }],
      handler: (message: string) => `You said: ${message}`,
    });
    await withServer(agent, async (base) => {
      const { status, json } = await send(base, "hi", { direct: true });
      expect(status).toBe(200);
      expect(json["response"].endsWith("hi")).toBe(true);
      expect(JSON.stringify(json)).not.toContain(INSTRUCTION_BLOCK);
    });
  });
});

describe("the text protocol", () => {
  it("a marker line is a need and prose around it is not", () => {
    const reply =
      "Happy to help.\n" +
      'GJALLAR_NEED {"field": "city", "question": "Which city?", "options": ["Tokyo", "Osaka"]}\n' +
      '  GJALLAR_NEED {"field": "check_in", "question": "When?"}\n' +
      'GJALLAR_NEED {"field": "city", "question": "again?"}\n';
    const found = parseMarked(reply)!;
    expect(found.needs.map((n) => n.field)).toEqual(["city", "check_in"]);
    expect(found.needs[0]!.options).toEqual(["Tokyo", "Osaka"]);
    expect(() => parseMarked(reply + "\nGJALLAR_NEED not json at all")).toThrow();
    expect(parseMarked("Which city would you like?")).toBeNull();
    expect(parseMarked("")).toBeNull();
  });

  it("a marker takes multiple as the tool does", () => {
    const found = parseMarked('GJALLAR_NEED {"field": "days", "question": "Which days?", "options": ["Mon", "Tue"], "multiple": true}')!;
    expect(found.needs[0]!.multiple).toBe(true);
    expect(() => parseMarked('GJALLAR_NEED {"field": "days", "question": "Which?", "multiple": true}')).toThrow(/choice_required/);
  });

  it("the instruction follows the customer's message", () => {
    const text = withInstruction("hotel please");
    expect(text.startsWith("hotel please\n\n[GJALLAR]")).toBe(true);
    expect(text.endsWith(INSTRUCTION_BLOCK)).toBe(true);
  });

  it("the simple API asks by default; explicit opt-out does neither", async () => {
    const seen: Record<string, string> = {};
    const on = buildAgent({
      name: "T",
      capabilities: [{ id: "x", name: "X" }],
      handler: (message: string) => {
        seen["on"] = message;
        return 'Sure!\nGJALLAR_NEED {"field": "city", "question": "Which city?", "options": ["Tokyo"]}';
      },
    });
    await withServer(on, async (base) => {
      const result = (await send(base, "hotel please")).json["result"];
      // The simple API's defaults: who sent it on top, how to ask below.
      expect(seen["on"]!.startsWith(`${GJALLAR_NOTICE}\n\nhotel please\n\n[GJALLAR]`)).toBe(true);
      expect(result["status"]["state"]).toBe(TASK_STATE_INPUT_REQUIRED);
      expect(result["metadata"]["gjallar"]["needs"][0]["field"]).toBe("city");
    });

    const off = buildAgent({
      name: "T", autoNeeds: false, gjallarNotice: false,
      handler: (message) => {
        seen["off"] = message;
        return 'GJALLAR_NEED {"field": "city", "question": "Which city?"}';
      },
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


describe("simple API missing-input defaults", () => {
  // A harness passed to change another setting must not switch the
  // missing-input protocol off: only an explicit false opts out, on the
  // harness or as the flag, and the flag wins over the harness.
  it.each(["build", "define"])("%s keeps missing input on with a supplied harness unless it opts out", async (entrypoint) => {
    const { defineAgent } = await import("../src/simple.js");
    const { HarnessConfig } = await import("../src/harness/config.js");
    const handler = () => 'GJALLAR_NEED {"field": "goal", "question": "What is your goal?"}';
    for (const [extra, state] of [
      [{}, TASK_STATE_INPUT_REQUIRED],
      [{ harness: new HarnessConfig() }, TASK_STATE_INPUT_REQUIRED],
      [{ harness: new HarnessConfig({ rateLimit: "120/min" }) }, TASK_STATE_INPUT_REQUIRED],
      [{ harness: new HarnessConfig({ autoNeeds: false }) }, "TASK_STATE_COMPLETED"],
      [{ autoNeeds: false }, "TASK_STATE_COMPLETED"],
      [{ harness: new HarnessConfig(), autoNeeds: false }, "TASK_STATE_COMPLETED"],
      [{ harness: new HarnessConfig({ autoNeeds: false }), autoNeeds: true }, TASK_STATE_INPUT_REQUIRED],
    ] as const) {
      const agent = entrypoint === "define"
        ? defineAgent({ name: "T", brain: handler, ...extra })
        : buildAgent({ name: "T", handler, ...extra });
      await withServer(agent, async (base) => {
        expect((await send(base, "help")).json["result"]["status"]["state"], JSON.stringify(extra)).toBe(state);
      });
    }
    expect(new HarnessConfig().autoNeeds).toBeNull(); // unset: the entrypoint decides
  });

  // GjallarAgent built by hand is left as it was: the instruction would change
  // the message an existing handler sees. Its harness decides.
  it("the class used directly keeps the protocol off until its harness turns it on", async () => {
    const { HarnessConfig } = await import("../src/harness/config.js");
    for (const [harness, state] of [
      [null, "TASK_STATE_COMPLETED"],
      [new HarnessConfig(), "TASK_STATE_COMPLETED"],
      [new HarnessConfig({ autoNeeds: true }), TASK_STATE_INPUT_REQUIRED],
    ] as const) {
      const agent = new GjallarAgent({ name: "T", capabilities: [{ id: "x", name: "X" }] });
      agent.harnessConfig = harness;
      agent.invoke(() => 'GJALLAR_NEED {"field": "goal", "question": "What is your goal?"}');
      await withServer(agent, async (base) => {
        expect((await send(base, "help")).json["result"]["status"]["state"]).toBe(state);
      });
    }
  });
});

it("plain serve enables missing input without a flag", async () => {
  const { serve } = await import("../src/simple.js");
  const server = await serve({
    name: "T", host: "127.0.0.1", port: 0,
    handler: () => 'GJALLAR_NEED {"field": "goal", "question": "What is your goal?"}',
  });
  try {
    const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
    const result = (await send(base, "help")).json["result"];
    expect(result["status"]["state"]).toBe(TASK_STATE_INPUT_REQUIRED);
    expect(result["metadata"]["gjallar"]["needs"][0]["field"]).toBe("goal");
  } finally {
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
});


describe("strict native arguments", () => {
  it.each([
    { field: "city", question: 7 },
    { field: "city\n", question: "Where?" },
    { field: "city", question: "Where?", options: null },
    { field: "city", question: "Where?", options: [7] },
    { field: "city", question: "Where?", options: ["A", "A"] },
    { field: "city", question: "x".repeat(201) },
    { field: "city", question: "Where?", kind: "confirm" },
    '{"field":"city","field":"town","question":"Where?"}',
  ])("rejects invalid values", async (args) => {
    const { needInputFromToolCall } = await import("../src/needs.js");
    expect(() => needInputFromToolCall(args)).toThrow();
  });
});


it("shared strict native fixture matrix", async () => {
  const { readFileSync } = await import("node:fs");
  const { NeedInputValidationError, needInputFromToolCall } = await import("../src/needs.js");
  const cases = JSON.parse(readFileSync(new URL("../../tests/fixtures/strict_needs.json", import.meta.url), "utf8"));
  // `arguments` is a tool call; `need` a need built from its wire keys;
  // `answers` the metadata.gjallar an answer arrives in (tests/test_needs.py).
  for (const entry of cases) {
    let result;
    if ("answers" in entry) {
      result = parseAnswers(entry.answers);
    } else {
      try {
        if ("need" in entry) {
          const { field, question, allow_free_text, ...init } = entry.need;
          const wireInit = allow_free_text === undefined ? init : { ...init, allowFreeText: allow_free_text };
          result = { needs: [new Need(field, question, wireInit).asDict()] };
        } else {
          result = { needs: needInputFromToolCall(entry.arguments).asWire() };
        }
      } catch (error) {
        expect(error).toBeInstanceOf(NeedInputValidationError);
        result = (error as InstanceType<typeof NeedInputValidationError>).asDict();
      }
    }
    expect(result, entry.name).toEqual(entry.expected);
  }
});

it("recorded errors require an explicit new valid reply or callable", async () => {
  const { runWithNeedRecording, clearRecordedError, needInputFromToolCall } = await import("../src/needs.js");
  runWithNeedRecording(() => {
    const stale = needInput("city", "Where?");
    const ask = needInputTool();
    expect(ask("Bad", "Where?")).toContain("invalid_format");
    expect(clearRecordedError(stale)).toBe(false);
    expect(() => takeRecorded()).toThrow();
    const scratch = needInputFromToolCall({ field: "city", question: "Where?" });
    expect(() => takeRecorded()).toThrow();
    expect(clearRecordedError(scratch)).toBe(true);
    expect(takeRecorded()).toBeNull();
    expect(ask("city", "Where?")).toContain("Recorded");
    ask("Bad", "Where?");
    expect(() => takeRecorded()).toThrow();
    expect(ask("city", "Where?")).toContain("Recorded");
    expect(takeRecorded()!.needs[0]!.field).toBe("city");
  });
});

it("direct types and kind invariants are strict", () => {
  for (const init of [{ required: 1 }, { allowFreeText: "yes" }, { options: null },
    { kind: "value", options: ["A"] }, { kind: "choice" }, { kind: "confirm", options: ["Yes", "Yes"] }]) {
    expect(() => needInput("city", "Where?", init as never)).toThrow();
  }
  expect(() => new NeedInput([{ field: "city" }] as never)).toThrow();
});

it("public error diagnostics cannot echo supplied values", async () => {
  const { NeedInputValidationError } = await import("../src/needs.js");
  const error = new NeedInputValidationError("secret@example.com", "private payload");
  expect(error.parameter).toBe("arguments");
  expect(error.issue).toBe("invalid_value");
  expect(error.message).not.toMatch(/secret|private/);
});


it("callable optional null means omitted; other wrong option types fail", async () => {
  const { runWithNeedRecording } = await import("../src/needs.js");
  for (const value of [null, undefined, false, 0, "A"]) {
    runWithNeedRecording(() => {
      const result = needInputTool()("city", "Where?", value as never);
      if (value == null) {
        expect(result).toContain("Recorded");
        expect(takeRecorded()!.needs[0]!.kind).toBe("value");
      } else {
        expect(result).toContain("invalid_need_input");
        expect(() => takeRecorded()).toThrow();
      }
    });
  }
});


it("callable bad positional signature records failure", async () => {
  const { runWithNeedRecording } = await import("../src/needs.js");
  for (const args of [[], ["city"], ["city", "Where?", [], "secret"], ["city", "Where?", ["A"], false, "secret"]]) {
    runWithNeedRecording(() => {
      const call = needInputTool() as (...args: unknown[]) => string;
      const result = call(...args);
      expect(result).toContain("invalid_need_input");
      expect(result).not.toContain("secret");
      expect(() => takeRecorded()).toThrow();
    });
  }
});


it("callable multiple marks a choice; null means omitted", async () => {
  const { runWithNeedRecording } = await import("../src/needs.js");
  for (const [options, multiple, recorded] of [
    [["Thai", "Sushi"], true, true],
    [["Thai", "Sushi"], null, false],
    [["Thai", "Sushi"], undefined, false],
    [["Thai", "Sushi"], false, false],
  ] as const) {
    runWithNeedRecording(() => {
      expect(needInputTool()("cuisines", "Which cuisines?", [...options], multiple)).toContain("Recorded");
      expect(takeRecorded()!.needs[0]!.multiple).toBe(recorded);
    });
  }
  for (const [options, multiple, issue] of [[null, true, "choice_required"], [["A"], "yes", "boolean_required"]] as const) {
    runWithNeedRecording(() => {
      const call = needInputTool() as (...args: unknown[]) => string;
      expect(call("cuisines", "Which cuisines?", options, multiple)).toContain(issue);
      expect(() => takeRecorded()).toThrow();
    });
  }
});
