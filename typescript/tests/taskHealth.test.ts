/**
 * Task health: a run of failed tasks makes Gjallar's question get a decline.
 * Mirrors ../tests/test_task_health.py; the rules, the validation messages and
 * the decline bytes come from the shared ../tests/vectors/task_health.json.
 */

import { once } from "node:events";
import { readFileSync } from "node:fs";
import type { AddressInfo } from "node:net";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { GjallarAgent } from "../src/agent.js";
import { HarnessConfig } from "../src/harness/config.js";
import { AgentRefusal, EmptyReply, HarnessReject } from "../src/harness/errors.js";
import { composePipeline } from "../src/harness/pipeline.js";
import type { HarnessPipeline, PipelineAgent } from "../src/harness/pipeline.js";
import { setGjallarLogLevel } from "../src/logger.js";
import { NeedInput, needInput } from "../src/needs.js";
import { createGjallarApp } from "../src/server.js";
import { buildAgent } from "../src/simple.js";
import {
  HEALTHY,
  RecentTasksFailed,
  TRIPPED_VERDICT,
  TaskHealth,
  TaskHealthMonitor,
  afterFailure,
  afterSuccess,
  answerWhileTripped,
  statusAt,
} from "../src/harness/taskHealth.js";
import type { HealthState, TaskHealthInit } from "../src/harness/taskHealth.js";

interface Step {
  at: number;
  event: "fail" | "ok" | "check";
  conversation?: string;
  started?: number;
  expect: string;
}

const VEC = JSON.parse(
  readFileSync(new URL("../../tests/vectors/task_health.json", import.meta.url), "utf-8"),
) as {
  defaults: Record<string, unknown>;
  tripped_verdict: string;
  probe_error_class: string;
  invalid_policies: { policy: Record<string, unknown>; error: string }[];
  scenarios: { name: string; policy?: Record<string, unknown>; steps: Step[] }[];
};

const CAMEL: Record<string, keyof TaskHealthInit> = {
  trip_after: "tripAfter",
  min_conversations: "minConversations",
  min_span_s: "minSpanS",
  retry_after_s: "retryAfterS",
  max_retry_after_s: "maxRetryAfterS",
};

function policy(overrides: Record<string, unknown> = {}): TaskHealth {
  const init: Record<string, unknown> = {};
  for (const [key, value] of Object.entries({ ...VEC.defaults, ...overrides })) {
    init[CAMEL[key]] = value;
  }
  return new TaskHealth(init as TaskHealthInit);
}

const QUESTION =
  "GJALLAR SELF-EVALUATION REQUEST\nRate YOUR fit.\n" +
  "<<<USER_TASK_START>>>\nbook a table for two\n<<<USER_TASK_END>>>";

beforeEach(() => {
  setGjallarLogLevel("warning");
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("task health rules (shared vectors)", () => {
  for (const scenario of VEC.scenarios) {
    it(scenario.name, () => {
      const rules = policy(scenario.policy);
      let state: HealthState = HEALTHY;
      for (const step of scenario.steps) {
        const startedAt = step.started ?? step.at;
        if (step.event === "fail") {
          state = afterFailure(state, rules, {
            now: step.at,
            startedAt,
            conversation: step.conversation ?? "",
            error: "NotFoundError",
          });
        } else if (step.event === "ok") {
          state = afterSuccess(state, { startedAt });
        }
        expect(statusAt(state, step.at), `${scenario.name} at t=${step.at}`).toBe(step.expect);
      }
    });
  }

  for (const c of VEC.invalid_policies) {
    it(`refuses ${JSON.stringify(c.policy)} when it is built`, () => {
      expect(() => policy(c.policy)).toThrow(new Error(c.error));
    });
  }

  it("refuses a non-finite time", () => {
    for (const key of ["minSpanS", "retryAfterS", "maxRetryAfterS"] as const) {
      for (const value of [Infinity, NaN]) {
        expect(() => new TaskHealth({ [key]: value })).toThrow(/task_health\./);
      }
    }
  });

  it("refuses a misspelled option", () => {
    expect(() => new TaskHealth({ tripafter: 5 } as unknown as TaskHealthInit)).toThrow(TypeError);
  });

  it("has the pinned defaults", () => {
    expect({ ...new TaskHealth() }).toEqual({ ...policy() });
  });
});

describe("what a tripped agent answers", () => {
  it("is the pinned decline, and the pinned error class", () => {
    expect(TRIPPED_VERDICT).toBe(VEC.tripped_verdict);
    expect(new RecentTasksFailed().name).toBe(VEC.probe_error_class);
    expect(RecentTasksFailed.name).toBe(VEC.probe_error_class);
  });

  it("gives only the probe word the error", () => {
    expect(() => answerWhileTripped("probe")).toThrow(RecentTasksFailed);
    expect(() => answerWhileTripped("  probe\n")).toThrow(RecentTasksFailed);
    for (const text of [QUESTION, "probe please", "PROBE", ""]) {
      expect(answerWhileTripped(text)).toBe(TRIPPED_VERDICT);
    }
  });
});

describe("TaskHealthMonitor", () => {
  const TRIPPED_LINE =
    "[gjallar] 3 tasks in a row failed (NotFoundError ×3) over 60 s. Answering Gjallar's " +
    '"can you do this?" with a decline until a task succeeds; offering again in 2 min.';
  const TRIAL_LINE =
    "[gjallar] Offering this agent to Gjallar again after its failures: the next task decides.";
  const HEALED_LINE =
    '[gjallar] A task succeeded: answering Gjallar\'s "can you do this?" normally again.';

  function trip(monitor: TaskHealthMonitor, setNow: (t: number) => void): void {
    const failures: readonly (readonly [number, string])[] = [
      [0, "c1"],
      [30, "c2"],
      [60, "c1"],
    ];
    for (const [at, conversation] of failures) {
      setNow(at);
      monitor.failed({ startedAt: at, conversation, error: "NotFoundError" });
    }
  }

  it("logs each change of state once", () => {
    let now = 0;
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const monitor = new TaskHealthMonitor(new TaskHealth(), () => now);
    trip(monitor, (t) => {
      now = t;
    });
    expect(monitor.declining()).toBe(true);
    expect(monitor.declining()).toBe(true);
    now = 180;
    expect(monitor.declining()).toBe(false);
    expect(monitor.declining()).toBe(false);
    monitor.succeeded({ startedAt: 179 });
    expect(warn.mock.calls.map((call) => call[0])).toEqual([TRIPPED_LINE, TRIAL_LINE, HEALED_LINE]);
  });

  it("logs the longer wait after a failed trial", () => {
    let now = 0;
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const monitor = new TaskHealthMonitor(new TaskHealth(), () => now);
    trip(monitor, (t) => {
      now = t;
    });
    warn.mockClear();
    now = 200;
    monitor.failed({ startedAt: 190, conversation: "c3", error: "NotFoundError" });
    expect(warn.mock.calls.map((call) => call[0])).toEqual([
      '[gjallar] A task failed again (NotFoundError). Declining Gjallar\'s "can you do this?" ' +
        "again; offering again in 4 min.",
    ]);
  });

  it("floors durations and keeps five error names in the tripped line", () => {
    let now = 0;
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const policy = new TaskHealth({
      tripAfter: 7,
      minConversations: 2,
      minSpanS: 0,
      retryAfterS: 7200,
      maxRetryAfterS: 7200,
    });
    const monitor = new TaskHealthMonitor(policy, () => now);
    const failures: readonly (readonly [number, string])[] = [
      [0, "E1"],
      [10, "E1"],
      [20, "E2"],
      [30, "E3"],
      [40, "E4"],
      [50, "E5"],
      [90.5, "E6"],
    ];
    failures.forEach(([at, error], i) => {
      now = at;
      monitor.failed({ startedAt: at, conversation: `c${i % 2}`, error });
    });
    expect(warn.mock.calls.map((call) => call[0])).toEqual([
      "[gjallar] 7 tasks in a row failed (E1 ×2, E2 ×1, E3 ×1, E4 ×1, E5 ×1) over 90 s. Answering " +
        'Gjallar\'s "can you do this?" with a decline until a task succeeds; offering again in 2 h.',
    ]);
  });
});

// --- In the pipeline ---------------------------------------------------------

const YES =
  '{"confidence": 0.9, "can_handle": true, "reasoning": "tables", "capabilities_matched": ["x"]}';

type Answer = string | NeedInput;

/** A task handler that fails until told otherwise, and remembers what it got. */
class Task {
  calls: string[] = [];
  error: (new (message: string) => Error) | null = Error;
  reply: Answer = "done";
  readonly handle = (message: string): Answer => {
    this.calls.push(message);
    if (this.error !== null) throw new this.error("the vendor answered 404");
    return this.reply;
  };
}

class Evaluator {
  calls: string[] = [];
  readonly handle = (message: string): string => {
    this.calls.push(message);
    return YES;
  };
}

function pipelineFor(
  task: (message: string) => Answer | Promise<Answer>,
  evaluate: ((message: string) => Answer) | null = null,
  init: ConstructorParameters<typeof HarnessConfig>[0] = {},
  clock: () => number = () => 0,
): HarnessPipeline {
  const agent: PipelineAgent = {
    evalHandler: evaluate,
    handleInvoke: (message) => task(message),
    handleEvalInvoke: (message) => (evaluate ?? task)(message),
  };
  const cfg = new HarnessConfig({
    signatureMode: "open",
    rateLimit: null,
    taskHealth: { minSpanS: 0 },
    ...init,
  });
  return composePipeline(agent, cfg, { clock });
}

function run(
  p: HarnessPipeline,
  message: string,
  opts: { isEval?: boolean; conversation?: string } = {},
): Promise<Answer> {
  return p.run({
    message,
    ctx: { contextId: opts.conversation ?? "c1", taskId: "t1" },
    clientIp: "203.0.113.7",
    gjallarMeta: {},
    requestId: "r1",
    isEval: opts.isEval ?? false,
  });
}

async function fail(
  p: HarnessPipeline,
  count = 3,
  errorType: abstract new (...args: never[]) => unknown = Error,
): Promise<void> {
  for (let i = 0; i < count; i += 1) {
    await expect(run(p, "book a table", { conversation: `c${i}` })).rejects.toBeInstanceOf(
      errorType,
    );
  }
}

describe("task health in the pipeline", () => {
  beforeEach(() => {
    // Each trip logs one warning; the monitor tests above check its text.
    vi.spyOn(console, "warn").mockImplementation(() => {});
  });

  it("HarnessConfig carries the default policy, or none", () => {
    expect({ ...(new HarnessConfig().taskHealth as TaskHealth) }).toEqual({ ...new TaskHealth() });
    expect(new HarnessConfig({ taskHealth: null }).taskHealth).toBeNull();
    expect(() => new HarnessConfig({ taskHealth: { tripAfter: 0 } })).toThrow(
      /task_health\.trip_after/,
    );
    // A `false` meant as "off" must not quietly leave it on.
    for (const stranger of [false, 0, "off", true, []]) {
      expect(() => new HarnessConfig({ taskHealth: stranger as never })).toThrow(TypeError);
    }
  });

  it("answers the question as before while healthy", async () => {
    const task = new Task();
    const evaluator = new Evaluator();
    const p = pipelineFor(task.handle, evaluator.handle);
    await fail(p, 2);
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES);
    expect(evaluator.calls).toEqual([QUESTION]);
  });

  it("declines without calling the evaluator or the handler once tripped", async () => {
    const task = new Task();
    const evaluator = new Evaluator();
    const p = pipelineFor(task.handle, evaluator.handle);
    await fail(p);
    task.calls = [];
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
    expect(evaluator.calls).toEqual([]);
    expect(task.calls).toEqual([]);
  });

  it("answers the probe with RecentTasksFailed once tripped", async () => {
    const p = pipelineFor(new Task().handle, new Evaluator().handle);
    await fail(p);
    await expect(run(p, "probe", { isEval: true })).rejects.toBeInstanceOf(RecentTasksFailed);
  });

  it("keeps the question from a broken handler when there is no evalLlm", async () => {
    const task = new Task();
    const p = pipelineFor(task.handle);
    await fail(p);
    task.calls = [];
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
    expect(task.calls).toEqual([]);
  });

  it("still runs tasks while tripped, and one success heals", async () => {
    const task = new Task();
    const p = pipelineFor(task.handle, new Evaluator().handle);
    await fail(p);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
    task.error = null;
    expect(await run(p, "book a table", { conversation: "c9" })).toBe("done");
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES);
  });

  it("counts a request for more input as a success", async () => {
    const task = new Task();
    const p = pipelineFor(task.handle, new Evaluator().handle);
    await fail(p, 2);
    task.error = null;
    task.reply = needInput("date", "Which date?");
    expect(await run(p, "book a table")).toBeInstanceOf(NeedInput);
    task.error = Error;
    await fail(p, 2);
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES); // the run restarted
    await fail(p, 1);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("counts an output filter that throws as a failed task", async () => {
    const task = new Task();
    task.error = null;
    const p = pipelineFor(task.handle, new Evaluator().handle, {
      outputFilters: [
        () => {
          throw new Error("filter bug");
        },
      ],
    });
    await fail(p);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  const busy = (): string => {
    throw new HarnessReject({
      httpStatus: 429,
      rpcCode: -32002,
      reason: "busy",
      what: "w",
      why: "y",
      fix: "f",
    });
  };

  it("counts a HarnessReject from the handler as the agent's refusal", async () => {
    const p = pipelineFor(busy, new Evaluator().handle);
    await fail(p, 3, AgentRefusal);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("counts an input validator refusing a request", async () => {
    const refuseOrder99 = (message: string): string => {
      if (message === "order 99") throw new TypeError("no such order");
      return message;
    };
    const p = pipelineFor(new Task().handle, new Evaluator().handle, {
      inputValidators: [refuseOrder99],
    });
    for (let i = 0; i < 3; i += 1) {
      await expect(run(p, "order 99", { conversation: `c${i}` })).rejects.toBeInstanceOf(TypeError);
    }
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("counts an input validator throwing HarnessReject as the agent's refusal", async () => {
    const task = new Task();
    task.error = null;
    const p = pipelineFor(task.handle, new Evaluator().handle, { inputValidators: [busy] });
    await fail(p, 3, AgentRefusal);
    expect(task.calls).toEqual([]);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("counts an output filter throwing HarnessReject as the agent's refusal", async () => {
    const task = new Task();
    task.error = null;
    const p = pipelineFor(task.handle, new Evaluator().handle, { outputFilters: [busy] });
    await fail(p, 3, AgentRefusal);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("keeps the refusal's what/why/fix under the call's request id", async () => {
    const p = pipelineFor(busy, new Evaluator().handle);
    const refused = (await run(p, "book a table").catch((e: unknown) => e)) as AgentRefusal;
    expect(refused).toBeInstanceOf(AgentRefusal);
    expect([refused.reason, refused.what, refused.why, refused.fix]).toEqual(["busy", "w", "y", "f"]);
    expect(refused.requestId).toBe("r1");
  });

  it("counts a blank reply", async () => {
    const task = new Task();
    task.error = null;
    task.reply = " \n";
    const p = pipelineFor(task.handle, new Evaluator().handle);
    await fail(p, 3, EmptyReply);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("counts an output filter that blanks the reply", async () => {
    const task = new Task();
    task.error = null;
    const p = pipelineFor(task.handle, new Evaluator().handle, { outputFilters: [() => ""] });
    await fail(p, 3, EmptyReply);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("never checks a request for more input for blankness", async () => {
    const task = new Task();
    task.error = null;
    task.reply = needInput("date", "Which date?");
    const p = pipelineFor(task.handle, new Evaluator().handle, { outputFilters: [() => ""] });
    expect(await run(p, "book a table")).toBeInstanceOf(NeedInput);
  });

  it("makes a blank answer to the question an error that does not count", async () => {
    const calls: string[] = [];
    const answerBlank = (message: string): string => {
      calls.push(message);
      return "\t";
    };
    const p = pipelineFor(new Task().handle, answerBlank);
    for (let i = 0; i < 4; i += 1) {
      await expect(run(p, QUESTION, { isEval: true, conversation: `c${i}` })).rejects.toBeInstanceOf(
        EmptyReply,
      );
    }
    expect(calls).toHaveLength(4); // never declined: the question's blank answers count nothing
  });

  it("does not count a HarnessReject answering the question", async () => {
    const calls: string[] = [];
    const refuse = (message: string): string => {
      calls.push(message);
      return busy();
    };
    const p = pipelineFor(new Task().handle, refuse);
    for (let i = 0; i < 4; i += 1) {
      await expect(run(p, QUESTION, { isEval: true, conversation: `c${i}` })).rejects.toBeInstanceOf(
        AgentRefusal,
      );
    }
    expect(calls).toHaveLength(4); // never declined: the question's refusals count nothing
  });

  it("matches the probe as it came off the wire, not as a validator rewrote it", async () => {
    // A validator must neither hide the probe nor turn a real question into an
    // error, which Gjallar reads as "yes".
    const rewrite = (message: string): string =>
      message === "probe" ? "PROBE (checked)" : message === QUESTION ? "probe" : message;
    const p = pipelineFor(new Task().handle, new Evaluator().handle, { inputValidators: [rewrite] });
    await fail(p);
    await expect(run(p, "probe", { isEval: true })).rejects.toBeInstanceOf(RecentTasksFailed);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("cannot let a validator that throws turn the decline into an error", async () => {
    const refuseQuestions = (message: string): string => {
      if (message === QUESTION) throw new TypeError("no questions");
      return message;
    };
    const p = pipelineFor(new Task().handle, new Evaluator().handle, {
      inputValidators: [refuseQuestions],
    });
    await fail(p);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("does not let a success from a call begun before the trip heal", async () => {
    let now = 0;
    const task = async (message: string): Promise<Answer> => {
      if (message !== "slow") throw new Error("the vendor answered 404");
      now = 60; // the outage trips the agent while this call still runs
      await fail(p);
      now = 70;
      return "done";
    };
    const p = pipelineFor(task, new Evaluator().handle, {}, () => now);
    now = 40;
    expect(await run(p, "slow")).toBe("done");
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("is off with taskHealth: null", async () => {
    const p = pipelineFor(new Task().handle, new Evaluator().handle, { taskHealth: null });
    await fail(p, 5);
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES);
  });
});

// --- Over /a2a ---------------------------------------------------------------

async function withServer(
  agent: GjallarAgent,
  fn: (url: string) => Promise<void>,
): Promise<void> {
  const server = createGjallarApp(agent).listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    await fn(`http://127.0.0.1:${port}/a2a`);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

async function post(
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

function send(text: string, opts: { flagged?: boolean; conversation?: string } = {}) {
  return {
    jsonrpc: "2.0",
    id: "1",
    method: "message/send",
    params: {
      message: {
        messageId: "m1",
        role: "ROLE_USER",
        contextId: opts.conversation ?? "c1",
        parts: [{ text, mediaType: "text/plain" }],
      },
      ...(opts.flagged ? { metadata: { gjallar: { intent: "self_evaluate" } } } : {}),
    },
  };
}

function wireAgent(): GjallarAgent {
  return buildAgent({
    name: "Health",
    capabilities: ["x"],
    handler: new Task().handle,
    evalLlm: new Evaluator().handle,
    harness: new HarnessConfig({ rateLimit: null, taskHealth: { minSpanS: 0 } }),
  });
}

async function tripOverA2a(url: string): Promise<void> {
  for (let i = 0; i < 3; i += 1) {
    const r = await post(url, send("book a table", { conversation: `c${i}` }));
    expect(r.json.error).toEqual({ code: -32000, message: "Internal handler error (Error)" });
  }
}

describe("task health over /a2a", () => {
  it("sends the decline once tripped", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(wireAgent(), async (url) => {
      await tripOverA2a(url);
      const r = await post(url, send(QUESTION, { flagged: true }));
      expect(r.status).toBe(200);
      expect(r.json.result.artifacts[0].parts[0].text).toBe(VEC.tripped_verdict);
    });
  });

  it("answers the probe with the handler error and one warning", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(wireAgent(), async (url) => {
      await tripOverA2a(url);
      warn.mockClear();
      error.mockClear();
      const r = await post(url, send("probe", { flagged: true }));
      expect(r.status).toBe(200);
      expect(r.json.error).toEqual({
        code: -32000,
        message: `Internal handler error (${VEC.probe_error_class})`,
      });
      const about = (calls: unknown[][]) =>
        calls.filter((call) => String(call[0]).includes("RecentTasksFailed"));
      expect(about(warn.mock.calls)).toHaveLength(1);
      expect(error).not.toHaveBeenCalled();
    });
  });

  it("counts failures on the direct route too", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(wireAgent(), async (url) => {
      for (let i = 0; i < 3; i += 1) {
        const r = await post(url, { message: "book a table", context_id: `c${i}` });
        expect(r.status).toBe(500);
      }
      const r = await post(url, send(QUESTION, { flagged: true }));
      expect(r.json.result.artifacts[0].parts[0].text).toBe(VEC.tripped_verdict);
    });
  });

  it("never trips on one conversation over the direct route", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(wireAgent(), async (url) => {
      for (let i = 0; i < 3; i += 1) {
        const r = await post(url, { message: "book a table", context_id: "same" });
        expect(r.status).toBe(500);
      }
      const r = await post(url, send(QUESTION, { flagged: true }));
      expect(r.json.result.artifacts[0].parts[0].text).toBe(YES);
    });
  });
});
