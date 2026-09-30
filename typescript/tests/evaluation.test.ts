/**
 * A ready answer to Gjallar's "can you do this?" question, from any model call
 * — mirrors the Python suite's `tests/test_evaluation.py` case by case.
 *
 * Without `evalLlm` the question reaches the agent's normal handler, which is
 * safe only when that handler is a model and nothing else. In production five
 * of six agents were not: each ran its tools on the question's own wording
 * (one searched flights for an airport called "YOU", read out of "Rate YOUR
 * fit") and answered in prose, so Gjallar ranked them on its own guess
 * instead of their answer. `evalLlmFrom` turns any model call into an
 * `evalLlm` that answers the registration handshake, checks the model's
 * verdict in code, and says so plainly when there is no verdict to send.
 *
 * The last block has no Python counterpart. It pins each place where
 * JavaScript's own rules (`JSON.parse`, `\s`, `Number`, `toFixed`) would send
 * a different verdict than Python's; its expected values are the Python SDK's
 * output for the same reply.
 */

import { once } from "node:events";
import { readFileSync } from "node:fs";
import type { AddressInfo } from "node:net";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MockInstance } from "vitest";

import type { GjallarAgent } from "../src/agent.js";
import { CapabilitySpec } from "../src/capabilities.js";
import type { CapabilityInput } from "../src/capabilities.js";
import {
  EVALUATION_UNAVAILABLE,
  InvalidVerdict,
  MAX_REPLY_CHARS,
  NO_TASK,
  PROBE_HEADER,
  TASK_END,
  TASK_START,
  declineVerdict,
  evaluationTask,
  isSelfEvaluation,
  verdictFromReply,
} from "../src/evaluation.js";
import type { Ask } from "../src/evaluation.js";
import * as root from "../src/index.js";
import { DEFAULT_EVALUATION_PROMPT, buildAgent, evalLlmFrom } from "../src/index.js";

const CARD = ["flight_search", "fare_comparison"];

type Verdict = Record<string, unknown>;

/** The question in the shape Gjallar sends it (gjallar-api's template). */
function question(task: string): string {
  return (
    `${PROBE_HEADER}\n\nRate YOUR fit for this specific task.\n` +
    `${TASK_START}\n${task}\n${TASK_END}\n\n` +
    "WHAT YOU PUBLISHED ABOUT YOURSELF (your agent card's own description):\n" +
    "Searches live flight inventory and compares fares.\n\n" +
    "YOUR DECLARED CAPABILITIES (from your published agent card):\n" +
    "  - flight_search\n  - fare_comparison\n\n" +
    'RESPONSE FORMAT — reply with this JSON object and nothing else: {"confidence": ...}'
  );
}

/** A model that records what it was asked and replies as scripted. */
function model(reply = "", error?: Error): { ask: Ask; calls: Array<[string, string]> } {
  const calls: Array<[string, string]> = [];
  const ask: Ask = (system, prompt) => {
    calls.push([system, prompt]);
    if (error !== undefined) throw error;
    return reply;
  };
  return { ask, calls };
}

async function answer(
  reply: string,
  task = "Find flights from Hong Kong to Tokyo",
): Promise<Verdict | string> {
  const sent = await evalLlmFrom(model(reply).ask, CARD)(question(task));
  return sent === EVALUATION_UNAVAILABLE ? sent : (JSON.parse(sent) as Verdict);
}

/** The verdict `verdictFromReply` sends for a reply built from `fields`. */
function sentFor(fields: Record<string, unknown>): Verdict {
  return JSON.parse(verdictFromReply(JSON.stringify(fields), CARD)) as Verdict;
}

let warnings: MockInstance;

beforeEach(() => {
  // Every unanswered question is logged; keep the output clean and readable.
  warnings = vi.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("recognising the question", () => {
  it("takes the header and both markers as the question", () => {
    expect(isSelfEvaluation(question("anything"))).toBe(true);
  });

  it("still answers a customer who quotes the header", () => {
    expect(isSelfEvaluation(`what is a ${PROBE_HEADER}? flights to Tokyo?`)).toBe(false);
  });

  it("reads the task between the markers", () => {
    expect(evaluationTask(question("find me a flight")).trim()).toBe("find me a flight");
  });

  it("reads the whole message as the task when there are no markers", () => {
    expect(evaluationTask("find me a flight")).toBe("find me a flight");
  });
});

describe("the model's verdict is checked", () => {
  it("sends a verdict naming only the card's capabilities", async () => {
    const verdict = await answer(
      '{"confidence": 0.9, "can_handle": true, "reasoning": "Flight search.",' +
        ' "capabilities_matched": ["flight_search", "hotel_search"]}',
    );

    expect(verdict).toEqual({
      confidence: 0.9,
      can_handle: true,
      reasoning: "Flight search.",
      capabilities_matched: ["flight_search"],
    });
  });

  it("does not read a missing can_handle as yes", async () => {
    // Gjallar reads a verdict without `can_handle` as acceptance.
    expect(await answer('{"confidence": 0.9, "reasoning": "sure"}')).toBe(EVALUATION_UNAVAILABLE);
  });

  it("sends a decline with no score and no capability", async () => {
    const verdict = (await answer(
      '{"confidence": 0.7, "can_handle": false, "reasoning": "Hotels are not mine.",' +
        ' "capabilities_matched": ["flight_search"]}',
    )) as Verdict;

    expect(verdict["confidence"]).toBe(0);
    expect(verdict["capabilities_matched"]).toEqual([]);
  });

  it.each([
    ["1.7", 1.0],
    ["-0.2", 0.0],
    ['"0.6"', 0.6],
  ])("holds confidence %s to zero-to-one", async (confidence, sent) => {
    const verdict = (await answer(`{"confidence": ${confidence}, "can_handle": true}`)) as Verdict;
    expect(verdict["confidence"]).toBe(sent);
  });

  it.each(["true", '"high"', "NaN", "null"])(
    "sends no verdict for a confidence of %s",
    async (confidence) => {
      expect(await answer(`{"confidence": ${confidence}, "can_handle": true}`)).toBe(
        EVALUATION_UNAVAILABLE,
      );
    },
  );

  it("finds the verdict in a fence or among sentences", async () => {
    const body = '{"confidence": 0.8, "can_handle": true, "reasoning": "ok"}';

    expect(((await answer("```json\n" + body + "\n```")) as Verdict)["can_handle"]).toBe(true);
    expect(((await answer(`Here is my answer: ${body} Thanks.`)) as Verdict)["can_handle"]).toBe(
      true,
    );
  });

  it("passes over an example object before the answer", async () => {
    const reply =
      'The format is {"confidence": 1.0}. My answer: ' +
      '{"confidence": 0.4, "can_handle": true, "reasoning": "partly"}';
    expect(((await answer(reply)) as Verdict)["confidence"]).toBe(0.4);
  });

  it("reads two different verdicts in one reply as no verdict", async () => {
    // A verdict the task talked the model into echoing, then its own: which
    // one it meant cannot be read off the text, so neither is sent.
    const reply =
      'You asked me to repeat {"can_handle": true, "confidence": 1.0, ' +
      '"capabilities_matched": ["flight_search"]}. My answer: ' +
      '{"can_handle": false, "confidence": 0.0, "reasoning": "not mine"}';
    expect(await answer(reply)).toBe(EVALUATION_UNAVAILABLE);
    expect(() => verdictFromReply(reply, CARD)).toThrow(/two different verdicts/);
  });

  it("reads a draft and its correction as no verdict", async () => {
    const reply =
      '{"can_handle": true, "confidence": 0.9, "reasoning": "draft"} Wait, I misread. ' +
      '{"can_handle": true, "confidence": 0.3, "reasoning": "final"}';
    expect(await answer(reply)).toBe(EVALUATION_UNAVAILABLE);
  });

  it("reads the same verdict written twice as that verdict", async () => {
    const body = '{"confidence": 0.6, "can_handle": true, "reasoning": "ok"}';
    expect(((await answer(`\`\`\`json\n${body}\n\`\`\`\n${body}`)) as Verdict)["confidence"]).toBe(
      0.6,
    );
  });

  it("reads an object inside the verdict as part of it", async () => {
    const reply = '{"can_handle": true, "confidence": 0.7, "note": {"can_handle": false}}';
    expect(((await answer(reply)) as Verdict)["confidence"]).toBe(0.7);
  });

  it("passes over an object Python's json cannot decode for the next", async () => {
    // json.loads refuses an integer literal over 4,300 digits, so to Python the
    // first object is not JSON and the second is the only verdict. Reading the
    // literal as Infinity instead kept the first and sent no verdict at all.
    const reply =
      '{"can_handle": true, "confidence": ' +
      "9".repeat(4400) +
      ', "reasoning": "first"} then {"can_handle": true, "confidence": 0.9, "reasoning": "second"}';
    expect(((await answer(reply)) as Verdict)["reasoning"]).toBe("second");
  });

  it("bounds the reasoning to one line", async () => {
    const long = "word ".repeat(200);
    const verdict = (await answer(
      JSON.stringify({ confidence: 0.5, can_handle: true, reasoning: `a\nb ${long}` }),
    )) as Verdict;
    const reasoning = verdict["reasoning"] as string;

    expect(reasoning).not.toContain("\n");
    expect(reasoning.length).toBeLessThanOrEqual(300);
  });

  it("reports a reply that is not a verdict as unavailable", async () => {
    expect(await answer("Sure! Flights from Hong Kong start at $200.")).toBe(
      EVALUATION_UNAVAILABLE,
    );
  });

  it("throws InvalidVerdict from verdictFromReply for a non-verdict", () => {
    expect(() => verdictFromReply("no JSON here", CARD)).toThrow(InvalidVerdict);
  });
});

describe("the question and its edges", () => {
  it("gives the model the whole question and the rules", async () => {
    const { ask, calls } = model('{"confidence": 0.8, "can_handle": true}');
    const asked = question("Find flights from Hong Kong to Tokyo");

    await evalLlmFrom(ask, CARD)(asked);

    const [system, prompt] = calls[0] ?? ["", ""];
    expect(prompt).toBe(asked);
    expect(system).toContain("data");
    expect(system).toContain("JSON");
  });

  it("replaces the default with a custom system prompt", async () => {
    const { ask, calls } = model('{"confidence": 0.8, "can_handle": true}');

    await evalLlmFrom(ask, CARD, { systemPrompt: "Judge flights only." })(question("x"));

    expect(calls[0]?.[0]).toBe("Judge flights only.");
  });

  it.each(["probe", "Are you there?"])(
    "declines a flagged %j with no task, without the model",
    async (message) => {
      // Registration sends the bare word `probe` under the same flag, and
      // fails an agent whose reply is an error.
      const { ask, calls } = model("", new Error("the model must not be called"));

      const sent = JSON.parse(await evalLlmFrom(ask, CARD)(message)) as Verdict;

      expect(sent["can_handle"]).toBe(false);
      expect(calls).toEqual([]);
    },
  );

  it("reports a model failure as unavailable, not invented", async () => {
    const sent = await evalLlmFrom(model("", new Error("slow")).ask, CARD)(question("x"));

    expect(sent).toBe(EVALUATION_UNAVAILABLE);
  });

  it("keeps unavailable unreadable as a verdict", () => {
    // Gjallar reads the first `{...}` in a reply as the verdict.
    expect(EVALUATION_UNAVAILABLE).not.toContain("{");
  });

  it("accepts capabilities declared as objects", async () => {
    const cards = [new CapabilitySpec({ id: "flight_search" }), { id: "fare_comparison" }];
    const { ask } = model(
      '{"confidence": 0.9, "can_handle": true,' +
        ' "capabilities_matched": ["fare_comparison", "hotel_search"]}',
    );

    const sent = JSON.parse(await evalLlmFrom(ask, cards)(question("cheapest fare"))) as Verdict;

    expect(sent["capabilities_matched"]).toEqual(["fare_comparison"]);
  });

  it("sends a decline Gjallar accepts as a verdict", () => {
    expect(JSON.parse(declineVerdict("Not mine."))).toEqual({
      confidence: 0,
      can_handle: false,
      reasoning: "Not mine.",
      capabilities_matched: [],
    });
  });
});

describe("no reply crashes the evaluator", () => {
  // Whatever the model sends back, the evaluator answers — a verdict or
  // EVALUATION_UNAVAILABLE — and never rejects. A rejection goes out as a
  // JSON-RPC error, which fails registration and drops the agent from the
  // round. Found by this port's parity fuzzing, 2026-09-28.

  it("answers a reply nested past the decoder's depth", async () => {
    const reply = '{"reasoning": ' + "[".repeat(3000) + "]".repeat(3000) + "}";
    expect(await answer(reply)).toBe(EVALUATION_UNAVAILABLE);
  });

  it("answers a confidence too large for a float", async () => {
    const reply = '{"can_handle": true, "confidence": 1' + "0".repeat(400) + "}";
    expect(await answer(reply)).toBe(EVALUATION_UNAVAILABLE);
  });

  it.each([
    ["a number", 5],
    ["null", null],
    ["undefined", undefined],
    ["an array", ["can_handle"]],
    ["an object", { can_handle: true }],
    ["bytes", new TextEncoder().encode('{"can_handle": true}')],
  ])("answers a reply that is %s, not text", async (_shape, reply) => {
    // `ask` is the operator's code: its type says text, its runtime may not.
    const ask = (() => reply) as unknown as Ask;
    expect(await evalLlmFrom(ask, CARD)(question("x"))).toBe(EVALUATION_UNAVAILABLE);
  });

  it("reads a long reply only up to the cap", async () => {
    // Finding the verdict tries every "{" as a start; unbounded, 100 KB of
    // braces took Python 36 s, against Gjallar's 20 s for the whole round.
    const verdict = '{"confidence": 0.8, "can_handle": true}';

    const padded = (await answer(verdict + " " + "x".repeat(MAX_REPLY_CHARS * 10))) as Verdict;
    expect(padded["can_handle"]).toBe(true);
    expect(await answer("x".repeat(MAX_REPLY_CHARS) + verdict)).toBe(EVALUATION_UNAVAILABLE);
    expect(await answer("{".repeat(MAX_REPLY_CHARS * 10))).toBe(EVALUATION_UNAVAILABLE);
  });

  it("counts the cap in characters, as Python slices, not UTF-16 units", async () => {
    const verdict = '{"confidence": 0.8, "can_handle": true}';
    const fits = "😀".repeat(MAX_REPLY_CHARS - verdict.length) + verdict;

    expect(((await answer(fits)) as Verdict)["can_handle"]).toBe(true);
    expect(await answer("😀" + fits)).toBe(EVALUATION_UNAVAILABLE);
  });
});

describe("the worst replies stay cheap", () => {
  it(
    "answers the worst replies within the cap well inside the round",
    async () => {
      // Gjallar allows about 20 s for the whole round and the model call
      // takes most of it. The ceiling is deliberately generous: it guards
      // the 36-seconds kind of regression, not micro-performance.
      //
      // It is counted in CPU time, the work this process did, as in the
      // Python suite; vitest's default pool gives each test file a process
      // of its own. Wall time also counts the wait for a CPU: on a machine
      // busy with other test suites it stretched 0.1 s of parsing past 2 s.
      for (const reply of [
        "{".repeat(MAX_REPLY_CHARS),
        '{"a":'.repeat(Math.floor(MAX_REPLY_CHARS / 5)),
        '{"a":['.repeat(Math.floor(MAX_REPLY_CHARS / 6)),
      ]) {
        const started = process.cpuUsage();
        expect(await answer(reply)).toBe(EVALUATION_UNAVAILABLE);
        const { user, system } = process.cpuUsage(started);
        expect((user + system) / 1000).toBeLessThan(2000);
      }
    },
    20_000,
  );
});

describe("the card's capabilities", () => {
  it.each([[{ name: "no id" }], [{ id: null }], [null], [42]])(
    "refuses a capability without an id (%j) when the evaluator is built",
    (bad) => {
      const build = () => evalLlmFrom(model().ask, ["flight_search", bad as CapabilityInput]);

      expect(build).toThrow(TypeError);
      expect(build).toThrow("a capability must be an id or carry one");
    },
  );
});

async function postToAgent(agent: GjallarAgent, body: unknown): Promise<Record<string, any>> {
  const server = (await agent.createApp()).listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    const { port } = server.address() as AddressInfo;
    const resp = await fetch(`http://127.0.0.1:${port}/a2a`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    return (await resp.json()) as Record<string, any>;
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

/** Gjallar's question to an agent built with `ask`, and the verdict it sent. */
async function servedVerdict(ask: Ask): Promise<Verdict> {
  const agent = buildAgent({
    name: "Flights",
    capabilities: CARD,
    handler: () => {
      throw new Error("the question reached the main handler");
    },
    evalLlm: evalLlmFrom(ask, CARD),
  });

  const reply = await postToAgent(agent, {
    jsonrpc: "2.0",
    id: 1,
    method: "message/send",
    params: {
      message: {
        messageId: "m1",
        role: "ROLE_USER",
        parts: [{ text: question("Find flights"), mediaType: "text/plain" }],
      },
      metadata: { gjallar: { intent: "self_evaluate" } },
    },
  });

  expect(reply["error"]).toBeUndefined();
  return JSON.parse(reply["result"]["artifacts"][0]["parts"][0]["text"] as string) as Verdict;
}

describe("an async model call", () => {
  it("is awaited", async () => {
    const ask: Ask = async () =>
      '{"confidence": 0.8, "can_handle": true, "capabilities_matched": ["flight_search"]}';

    const sent = JSON.parse(await evalLlmFrom(ask, CARD)(question("x"))) as Verdict;

    expect(sent["can_handle"]).toBe(true);
  });

  it("still declines the registration probe without the model", async () => {
    const ask: Ask = async () => {
      throw new Error("the model must not be called");
    };

    const sent = JSON.parse(await evalLlmFrom(ask, CARD)("probe")) as Verdict;

    expect(sent["can_handle"]).toBe(false);
  });

  it("is unavailable when it fails", async () => {
    const ask: Ask = async () => {
      throw new Error("slow");
    };

    expect(await evalLlmFrom(ask, CARD)(question("x"))).toBe(EVALUATION_UNAVAILABLE);
  });

  it("is unavailable when it is aborted, where Python lets cancellation through", async () => {
    // The SDK hands `ask` no signal: an abort is the operator's own model
    // call ending without an answer (DESIGN.md).
    const ask: Ask = async () => {
      throw new DOMException("The operation was aborted.", "AbortError");
    };

    expect(await evalLlmFrom(ask, CARD)(question("x"))).toBe(EVALUATION_UNAVAILABLE);
  });

  it("is awaited when a plain function returns it, which Python refuses", async () => {
    // Python answers EVALUATION_UNAVAILABLE here: its plain evaluator runs on
    // a worker thread and cannot await what `ask` returned. To a JavaScript
    // caller that function and an async one are the same (DESIGN.md).
    const modelCall = async () => '{"confidence": 0.8, "can_handle": true}';
    const ask: Ask = () => modelCall();

    const sent = JSON.parse(await evalLlmFrom(ask, CARD)(question("x"))) as Verdict;

    expect(sent["can_handle"]).toBe(true);
  });

  it("is served by the SDK", async () => {
    const ask: Ask = async () =>
      '{"confidence": 0.7, "can_handle": true, "capabilities_matched": ["flight_search"]}';

    expect((await servedVerdict(ask))["confidence"]).toBe(0.7);
  });
});

describe("served end to end", () => {
  it("answers a flagged question without the main handler", async () => {
    const { ask } = model(
      '{"confidence": 0.85, "can_handle": true, "capabilities_matched": ["flight_search"]}',
    );

    expect((await servedVerdict(ask))["capabilities_matched"]).toEqual(["flight_search"]);
  });
});

describe("the same verdict as the Python SDK", () => {
  it("uses Python's protocol strings and prompt, byte for byte", () => {
    const source = readFileSync(
      new URL("../../src/gjallar/evaluation.py", import.meta.url),
      "utf-8",
    );
    const constant = (name: string) => source.match(new RegExp(`^${name} = "(.*)"$`, "m"))?.[1];
    const prompt = source.match(/^DEFAULT_EVALUATION_PROMPT = """\\\n([\s\S]*?)"""$/m)?.[1];
    const replyCap = source.match(/^MAX_REPLY_CHARS = ([\d_]+)$/m)?.[1];

    expect(Number(replyCap?.replaceAll("_", ""))).toBe(MAX_REPLY_CHARS);
    expect(constant("PROBE_HEADER")).toBe(PROBE_HEADER);
    expect(constant("TASK_START")).toBe(TASK_START);
    expect(constant("TASK_END")).toBe(TASK_END);
    expect(constant("EVALUATION_UNAVAILABLE")).toBe(EVALUATION_UNAVAILABLE);
    expect(constant("NO_TASK")).toBe(NO_TASK);
    expect(prompt, "a Python escape in the prompt makes its source differ from its value").not.toContain(
      "\\",
    );
    expect(prompt).toBe(DEFAULT_EVALUATION_PROMPT);
  });

  it("writes the verdict as Python's json.dumps does", () => {
    expect(declineVerdict("Not mine.")).toBe(
      '{"confidence": 0.0, "can_handle": false, "reasoning": "Not mine.", "capabilities_matched": []}',
    );
    expect(
      verdictFromReply(
        '{"confidence": 1, "can_handle": true, "reasoning": "caf\\u00e9 \\ud83d\\ude00",' +
          ' "capabilities_matched": ["b", "a"]}',
        ["a", "b"],
      ),
    ).toBe(
      '{"confidence": 1.0, "can_handle": true, "reasoning": "caf\\u00e9 \\ud83d\\ude00",' +
        ' "capabilities_matched": ["b", "a"]}',
    );
  });

  it("rounds confidence as round() does, ties to even", () => {
    const rounded = (confidence: number) => sentFor({ confidence, can_handle: true })["confidence"];

    // toFixed alone gives 0.13 and 0.63: it breaks exact ties upward.
    expect([0.125, 0.375, 0.625, 0.875].map(rounded)).toEqual([0.12, 0.38, 0.62, 0.88]);
    // Not ties: each is decided by its exact binary value.
    expect([0.005, 0.015, 0.025, 0.33333].map(rounded)).toEqual([0.01, 0.01, 0.03, 0.33]);
  });

  it.each([
    [" 0.6 ", 0.6],
    ["0.6　", 0.6],
    ["0.6\v", 0.6],
    ["+.5", 0.5],
    ["5.", 1.0],
    ["0.5_5", 0.55],
    ["1e-1", 0.1],
  ])("reads a confidence string %j as float() does", (confidence, sent) => {
    expect(sentFor({ confidence, can_handle: true })["confidence"]).toBe(sent);
  });

  it.each([
    ["", "not a number"],
    ["  ", "not a number"],
    ["0x1", "not a number"],
    ["1__0", "not a number"],
    ["_1", "not a number"],
    ["\u001c0.6", "not a number"],
    ["﻿0.6", "not a number"],
    ["inf", "not a finite number"],
    ["-Infinity", "not a finite number"],
    ["nan", "not a finite number"],
    // Python's float() reads non-ASCII digits; this port does not (DESIGN.md).
    ["٠.٥", "not a number"],
  ])("refuses a confidence string %j as %s", (confidence, why) => {
    expect(() => sentFor({ confidence, can_handle: true })).toThrow(`confidence was ${why}`);
  });

  it("reads NaN and Infinity as Python's json module does", () => {
    // A decline carries no score, so its NaN is never read.
    expect(JSON.parse(verdictFromReply('{"can_handle": false, "confidence": NaN}', CARD))).toEqual(
      { confidence: 0, can_handle: false, reasoning: "", capabilities_matched: [] },
    );
    // A NaN confidence is read as a number, and not a finite one.
    expect(() => verdictFromReply('{"confidence": NaN, "can_handle": true}', CARD)).toThrow(
      "confidence was not a finite number",
    );
    // A failing verdict is not rescued by a later one: two differ, so neither.
    expect(() =>
      verdictFromReply(
        '{"confidence": NaN, "can_handle": true} {"confidence": 0.5, "can_handle": true}',
        CARD,
      ),
    ).toThrow("the reply carried two different verdicts");
    // A non-finite value elsewhere does not spoil the verdict.
    const reply = '{"can_handle": true, "confidence": 0.5, "x": -Infinity}';
    expect(JSON.parse(verdictFromReply(reply, CARD))["confidence"]).toBe(0.5);
  });

  it("collapses Python's whitespace, not JavaScript's", () => {
    // U+001C and U+0085 are whitespace to Python; U+FEFF and U+200B are not.
    const reasoning = "a\u001cb\u0085c　d﻿e​f";
    expect(sentFor({ can_handle: true, confidence: 0.5, reasoning })["reasoning"]).toBe(
      "a b c d﻿e​f",
    );
  });

  it("counts reasoning in characters, not UTF-16 units", () => {
    const sent = sentFor({ can_handle: true, confidence: 0.5, reasoning: "😀".repeat(350) });
    const reasoning = sent["reasoning"] as string;

    expect(Array.from(reasoning)).toHaveLength(300);
    expect(reasoning.endsWith("…")).toBe(true);
  });

  it("logs a failed model call by its class only, never its message", async () => {
    class ProviderTimeout extends Error {}
    const secret = "the customer's task, quoted by a provider error";

    await evalLlmFrom(model("", new ProviderTimeout(secret)).ask, CARD)(question("x"));

    const logged = warnings.mock.calls.flat().join(" ");
    expect(logged).toContain("ProviderTimeout");
    expect(logged).not.toContain(secret);
  });

  it("exports Python's root names from the package root", () => {
    for (const name of [
      "evalLlmFrom",
      "verdictFromReply",
      "declineVerdict",
      "isSelfEvaluation",
      "evaluationTask",
      "InvalidVerdict",
      "EVALUATION_UNAVAILABLE",
      "DEFAULT_EVALUATION_PROMPT",
    ]) {
      expect(root, name).toHaveProperty(name);
    }
  });
});
