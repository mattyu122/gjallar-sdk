/**
 * The current-conversation history tool (src/historyTool.ts). Mirrors
 * ../tests/test_history_tool.py: the schema in every provider's envelope, and
 * the executor a model's tool call runs through — who may be read, how far
 * back, how much, and what the model is told when a read did not happen.
 *
 * Every result both SDKs must produce comes from the shared
 * ../tests/vectors/history_tool.json, compared as text. A fake Gjallar stands
 * in for the callback endpoint: it pages a stored conversation the way the
 * real one does (the newest `limit` messages below the cursor, oldest first)
 * and records every request it receives.
 */

import { once } from "node:events";
import { readFileSync } from "node:fs";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import * as history from "../src/history.js";
import { Callback } from "../src/history.js";
import {
  BEFORE_SEQUENCE_DESCRIPTION,
  FETCH_TOOL_DESCRIPTION,
  FETCH_TOOL_NAME,
  FETCH_TOOL_PARAMETERS_SCHEMA,
  HistoryToolLimits,
  fetchToolFunction,
  runFetchTool,
} from "../src/historyTool.js";
import type { FetchToolResult, FetchToolSuccess } from "../src/historyTool.js";
import * as sdk from "../src/index.js";
import { createGjallarApp } from "../src/server.js";
import { buildAgent } from "../src/simple.js";
import { fetchTool, recallTool } from "../src/toolFormats.js";
import { everyCallVerified } from "./verifiedCalls.js";

const URL_ = "http://hub.test/api/v1/agent-callback/history";
const TOKEN = "tok-secret-123";

const realPost = history.transport.post;

afterEach(() => {
  history.transport.post = realPost;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

interface Row {
  message_id: string;
  role: string;
  content: string;
  sequence_num: number;
  created_at: string | null;
}

type Body = Record<string, unknown>;
type Reply = history.HistoryResponse | Error | null;

/** `exchanges` stored exchanges: Gjallar's ask, then this agent's answer. */
function stored(exchanges: number, size = 10): Row[] {
  const rows: Row[] = [];
  for (let i = 0; i < exchanges; i += 1) {
    for (const [half, role] of [[1, "user"], [2, "assistant"]] as const) {
      const seq = 2 * i + half;
      rows.push({
        message_id: `row${i}:${half === 1 ? "asked" : "answered"}`,
        role,
        content: `m${seq}`.padEnd(size, "."),
        sequence_num: seq,
        created_at: `2026-11-17T10:${String(seq).padStart(2, "0")}:00Z`,
      });
    }
  }
  return rows;
}

function response(statusCode: number, payload: unknown = null): history.HistoryResponse {
  return { statusCode, json: () => payload };
}

/** The callback endpoint, paging one stored conversation. */
class FakeGjallar {
  readonly requests: Body[] = [];
  readonly tokens: string[] = [];

  constructor(
    private readonly rows: Row[],
    private readonly answer: (body: Body) => Reply | Promise<Reply> = () => null,
  ) {
    history.transport.post = async (_url, opts) => {
      const body = opts.json as Body;
      this.requests.push({ ...body });
      this.tokens.push(opts.headers["Authorization"] ?? "");
      const reply = await this.answer(body);
      if (reply instanceof Error) throw reply;
      return reply ?? this.page(body);
    };
  }

  private page(body: Body): history.HistoryResponse {
    const cursor = body["before_sequence"] as number | undefined;
    const below = this.rows.filter((r) => cursor === undefined || r.sequence_num < cursor);
    const page = below.slice(-(body["limit"] as number));
    return response(200, {
      context_id: "ctx-agent-conversation",
      messages: page,
      has_more: below.length > page.length,
      total_in_conversation: this.rows.length,
    });
  }
}

const invocation = <T>(fn: () => Promise<T>, token = TOKEN): Promise<T> =>
  history.runWithCallback(new Callback({ url: URL_, token }), fn);

function read(result: FetchToolResult): FetchToolSuccess {
  if (result.status !== "success") throw new Error(`nothing read: ${JSON.stringify(result)}`);
  return result;
}

const sequences = (result: FetchToolResult): number[] => read(result).messages.map((m) => m.sequence);

const timedOut = (): Error => new DOMException("slow", "TimeoutError");
const unreachable = (): Error => new TypeError("fetch failed");

// ---------------------------------------------------------------------------
// Every result both SDKs must produce, byte for byte
// ---------------------------------------------------------------------------

interface Fault {
  before_sequence: number | null;
  status?: number;
  body?: unknown;
  raise?: "timeout" | "network";
}

interface VectorCase {
  name: string;
  invocation: "none" | "no_callback" | "callback";
  stored: Row[];
  faults?: Fault[];
  calls: { arguments: Body; limits?: Record<string, number>; result: unknown }[];
  requests: Body[];
}

const VEC = JSON.parse(
  readFileSync(new URL("../../tests/vectors/history_tool.json", import.meta.url), "utf-8"),
) as { cases: VectorCase[] };

const LIMIT_OPTIONS: Record<string, string> = {
  page_size: "pageSize",
  max_reads: "maxReads",
  max_output_chars: "maxOutputChars",
  timeout_s: "timeoutS",
};

function limitsFrom(snake: Record<string, number> = {}): HistoryToolLimits {
  const init: Record<string, number> = {};
  for (const [key, value] of Object.entries(snake)) {
    const option = LIMIT_OPTIONS[key];
    if (option === undefined) throw new Error(`history_tool.json names an unknown limit: ${key}`);
    init[option] = value;
  }
  return new HistoryToolLimits(init);
}

function faulty(faults: Fault[]): (body: Body) => Reply {
  return (body) => {
    const fault = faults.find((f) => f.before_sequence === (body["before_sequence"] ?? null));
    if (fault === undefined) return null;
    if (fault.raise !== undefined) return fault.raise === "timeout" ? timedOut() : unreachable();
    return response(fault.status ?? 200, fault.body ?? null);
  };
}

describe("shared vectors: history_tool.json", () => {
  it("holds the cases the Python build produced", () => {
    expect(VEC.cases.length).toBeGreaterThanOrEqual(23);
  });

  it.each(VEC.cases)("$name", async (vector) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const fake = new FakeGjallar(vector.stored, faulty(vector.faults ?? []));
    const calls = async (): Promise<void> => {
      for (const call of vector.calls) {
        const tool = fetchToolFunction({ limits: limitsFrom(call.limits) });
        expect(await tool(call.arguments)).toBe(JSON.stringify(call.result));
      }
    };
    if (vector.invocation === "none") {
      await calls();
    } else {
      const callback =
        vector.invocation === "callback" ? new Callback({ url: URL_, token: TOKEN }) : null;
      await history.runWithCallback(callback, calls);
    }
    expect(fake.requests).toEqual(vector.requests);
  });
});

// ---------------------------------------------------------------------------
// The schema half
// ---------------------------------------------------------------------------

describe("fetchTool", () => {
  const definition = {
    name: FETCH_TOOL_NAME,
    description: FETCH_TOOL_DESCRIPTION,
  };

  it("carries the one definition in all five envelope families", () => {
    expect(fetchTool("openai")).toEqual({
      type: "function",
      function: { ...definition, parameters: FETCH_TOOL_PARAMETERS_SCHEMA },
    });
    expect(fetchTool("openai-responses")).toEqual({
      type: "function",
      ...definition,
      parameters: FETCH_TOOL_PARAMETERS_SCHEMA,
    });
    expect(fetchTool("claude-sonnet-5-5")).toEqual({
      ...definition,
      input_schema: FETCH_TOOL_PARAMETERS_SCHEMA,
    });
    expect(fetchTool("gemini")).toEqual({
      functionDeclarations: [{ ...definition, parameters: FETCH_TOOL_PARAMETERS_SCHEMA }],
    });
    expect(fetchTool("bedrock")).toEqual({
      toolSpec: { ...definition, inputSchema: { json: FETCH_TOOL_PARAMETERS_SCHEMA } },
    });
  });

  it("defaults to the openai envelope", () => {
    expect(fetchTool()).toEqual(fetchTool("openai"));
  });

  it("lets the model supply a position and nothing that names a scope", () => {
    // Whose history is read comes from the invocation. A parameter that named
    // a conversation, an agent, a customer or an address would let a model
    // ask for someone else's.
    expect(Object.keys(FETCH_TOOL_PARAMETERS_SCHEMA.properties)).toEqual(["before_sequence"]);
    expect(FETCH_TOOL_PARAMETERS_SCHEMA).not.toHaveProperty("required");
  });

  it("is a different tool from recall", () => {
    expect(recallTool("anthropic")["name"]).toBe("recall_past_conversations");
    expect(fetchTool("anthropic")["name"]).not.toBe(recallTool("anthropic")["name"]);
  });

  it("is exported from the package root, with its executor", () => {
    expect(sdk.fetchTool).toBe(fetchTool);
    expect(sdk.runFetchTool).toBe(runFetchTool);
    expect(sdk.fetchToolFunction).toBe(fetchToolFunction);
    expect(sdk.HistoryToolLimits).toBe(HistoryToolLimits);
    expect(sdk.FETCH_TOOL_NAME).toBe(FETCH_TOOL_NAME);
  });
});

describe("fetchToolFunction", () => {
  it("is named as the tool, which is what a framework registers", () => {
    expect(fetchToolFunction().name).toBe(FETCH_TOOL_NAME);
  });

  it("never throws: outside an invocation it resolves to a result", async () => {
    expect(JSON.parse(await fetchToolFunction()())).toMatchObject({ status: "unavailable" });
  });
});

describe("HistoryToolLimits", () => {
  it("starts small", () => {
    expect({ ...new HistoryToolLimits() }).toEqual({
      pageSize: 20,
      maxReads: 2,
      maxOutputChars: 16_000,
      timeoutS: 10,
    });
  });

  it.each([
    { pageSize: 0 },
    { pageSize: 501 },
    { pageSize: 2.5 },
    { maxReads: 0 },
    { maxReads: 11 },
    { maxOutputChars: 0 },
    { timeoutS: 0 },
    { timeoutS: Number.NaN },
    { maxReads: null as unknown as number },
  ])("refuses %o when the tool is defined", (bad) => {
    expect(() => new HistoryToolLimits(bad)).toThrow(RangeError);
  });
});

// ---------------------------------------------------------------------------
// What the vectors cannot express
// ---------------------------------------------------------------------------

describe("positions the model may ask", () => {
  it.each([[[]], [{ n: 1 }]])("refuses before_sequence %o without a read", async (bad) => {
    const fake = new FakeGjallar(stored(3));
    const result = await invocation(() => runFetchTool({ before_sequence: bad }));
    expect(result).toMatchObject({ status: "error", code: "invalid_arguments", reads_remaining: 2 });
    expect(fake.requests).toEqual([]);
  });

  it.each(["before_sequence=3", 3, [3]])("refuses arguments that are not an object: %o", async (bad) => {
    new FakeGjallar(stored(1));
    const result = await invocation(() => runFetchTool(bad));
    expect(result).toMatchObject({ status: "error", code: "invalid_arguments" });
  });
});

describe("budgets belong to the invocation", () => {
  it("reads made at once share one budget", async () => {
    const fake = new FakeGjallar(stored(4));
    const limits = new HistoryToolLimits({ pageSize: 8, maxReads: 1 });
    const results = await invocation(() =>
      Promise.all(Array.from({ length: 5 }, () => runFetchTool(undefined, { limits }))),
    );
    expect(results.map((r) => r.status)).toEqual(Array(5).fill("success"));
    expect(results.map((r) => read(r).from_cache)).toEqual([false, true, true, true, true]);
    expect(fake.requests).toEqual([{ limit: 8 }]);
  });

  it("another wrapper does not start the count again", async () => {
    const fake = new FakeGjallar(stored(6));
    const limits = new HistoryToolLimits({ pageSize: 2, maxReads: 1 });
    const again = await invocation(async () => {
      const first = JSON.parse(await fetchToolFunction({ limits })()) as FetchToolSuccess;
      return JSON.parse(
        await fetchToolFunction({ limits })({ before_sequence: first.next_before_sequence }),
      ) as FetchToolResult;
    });
    expect(again).toMatchObject({ status: "budget_exhausted", code: "read_limit" });
    expect(fake.requests.length).toBe(1);
  });

  it("the next invocation starts with a full budget and nothing held", async () => {
    const fake = new FakeGjallar(stored(4));
    const limits = new HistoryToolLimits({ pageSize: 2, maxReads: 1 });
    for (let i = 0; i < 2; i += 1) {
      const result = await invocation(() => runFetchTool(undefined, { limits }));
      expect(read(result).from_cache).toBe(false);
    }
    expect(fake.requests.length).toBe(2);
    // A position the first invocation handed out means nothing to the next.
    const stale = await invocation(() => runFetchTool({ before_sequence: 3 }, { limits }));
    expect(stale).toMatchObject({ code: "cursor_not_issued" });
  });

  it("invocations running at once keep their own token and ledger", async () => {
    let arrived = 0;
    let release = (): void => {};
    const together = new Promise<void>((resolve) => (release = resolve));
    const fake = new FakeGjallar(stored(2), async () => {
      arrived += 1;
      if (arrived === 4) release();
      await together;
      return null;
    });
    const tool = fetchToolFunction({ limits: new HistoryToolLimits({ maxReads: 1 }) });
    const answers = await Promise.all(
      [0, 1, 2, 3].map((i) =>
        invocation(async () => {
          const first = JSON.parse(await tool()) as FetchToolSuccess;
          const second = JSON.parse(await tool()) as FetchToolSuccess;
          return [first.from_cache, second.from_cache];
        }, `tok-${i}`),
      ),
    );
    expect(answers).toEqual(Array(4).fill([false, true]));
    expect([...fake.tokens].sort()).toEqual([0, 1, 2, 3].map((i) => `Bearer tok-${i}`));
  });
});

describe("a read that did not happen", () => {
  it.each<[string, () => Reply, string, string]>([
    ["a 403", () => response(403), "permission_denied", "token_rejected"],
    ["a body that is a list", () => response(200, []), "error", "malformed_response"],
    ["no body at all", () => response(200, null), "error", "malformed_response"],
    [
      "messages that are not a list",
      () => response(200, { messages: "none", has_more: false }),
      "error",
      "malformed_response",
    ],
    ["no has_more", () => response(200, { messages: [] }), "error", "malformed_response"],
    [
      "an empty page that says more exists",
      () => response(200, { messages: [], has_more: true }),
      "error",
      "malformed_response",
    ],
    [
      "a transport that cannot decode the body",
      () => ({ statusCode: 200, json: () => JSON.parse("not json") as unknown }),
      "error",
      "malformed_response",
    ],
    ["an aborted request", () => new DOMException("aborted", "AbortError"), "error", "timeout"],
    ["anything else", () => new Error("anything else"), "error", "unexpected"],
  ])("%s is named and does not look empty", async (_name, reply, status, code) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    new FakeGjallar(stored(2), reply);
    const result = await invocation(() => runFetchTool());
    expect(result).toMatchObject({ status, code });
    expect(result).not.toHaveProperty("messages");
    expect(result.coverage).toContain("unknown, not absent");
    expect(result.coverage).toContain("instead of guessing");
  });

  it.each<[string, () => Promise<Response>, string]>([
    ["undecodable JSON", async () => new Response("<html>", { status: 200 }), "malformed_response"],
    ["a timeout", async () => Promise.reject(timedOut()), "timeout"],
    ["a refused connection", async () => Promise.reject(unreachable()), "network"],
  ])("%s from the real transport is named too", async (_name, fetched, code) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.stubGlobal("fetch", fetched);
    const result = await invocation(() => runFetchTool());
    expect(result).toMatchObject({ status: "error", code });
  });

  it("is logged, and neither the log nor the result holds the credential", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    new FakeGjallar(stored(2), () => new TypeError(`${URL_} ${TOKEN}`));
    const text = await invocation(() => fetchToolFunction()());
    expect(JSON.parse(text)).toMatchObject({ code: "network" });
    const logged = warn.mock.calls.flat().join("\n");
    expect(logged).toContain("history tool: nothing read (error/network)");
    for (const secret of [TOKEN, URL_, "hub.test"]) {
      expect(logged).not.toContain(secret);
      expect(text).not.toContain(secret);
    }
  });

  it("a read that worked says nothing about the credential or the scope", async () => {
    new FakeGjallar(stored(2));
    const text = await invocation(() => fetchToolFunction()());
    expect(JSON.parse(text)).toMatchObject({ status: "success", returned: 4 });
    for (const secret of [TOKEN, URL_, "hub.test", "ctx-agent-conversation", "Bearer"]) {
      expect(text).not.toContain(secret);
    }
  });
});

// ---------------------------------------------------------------------------
// Through the server: the invocation server.ts opens is the one the tool reads
// ---------------------------------------------------------------------------

async function ask(handler: () => Promise<string>, tokens: (string | null)[]): Promise<void> {
  const agent = buildAgent({ name: "T", capabilities: ["x"], signatureMode: "open", handler });
  const server = createGjallarApp(agent).listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    for (const token of tokens) {
      const params: Body = {
        message: { messageId: "m1", role: "ROLE_USER", parts: [{ text: "hi", mediaType: "text/plain" }] },
        ...(token === null ? {} : { metadata: { gjallar: { callback: { url: URL_, token } } } }),
      };
      const resp = await fetch(`http://127.0.0.1:${port}/a2a`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", id: "1", method: "message/send", params }),
      });
      expect(resp.status).toBe(200);
      await resp.text();
    }
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

describe("through the server", () => {
  it("a handler reads with its own invocation's token, and budgets do not carry over", async () => {
    everyCallVerified();
    const fake = new FakeGjallar(stored(2));
    const tool = fetchToolFunction({ limits: new HistoryToolLimits({ maxReads: 1 }) });
    const seen: FetchToolResult[] = [];
    await ask(async () => {
      const text = await tool();
      seen.push(JSON.parse(text) as FetchToolResult);
      return text;
    }, ["tok-1", "tok-2"]);
    expect(seen.map((r) => r.status)).toEqual(["success", "success"]);
    expect(fake.tokens).toEqual(["Bearer tok-1", "Bearer tok-2"]);
  });

  it("a request without history access gets the truth", async () => {
    const fake = new FakeGjallar(stored(2));
    const seen: FetchToolResult[] = [];
    await ask(async () => {
      const text = await fetchToolFunction()();
      seen.push(JSON.parse(text) as FetchToolResult);
      return text;
    }, [null]);
    expect(seen).toMatchObject([{ status: "unavailable", code: "callback_not_provided" }]);
    expect(fake.requests).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// One tool, two languages
// ---------------------------------------------------------------------------

describe("cross-language parity", () => {
  const PY = readFileSync(new URL("../../src/gjallar/history_tool.py", import.meta.url), "utf-8");

  /**
   * Join a Python implicit-concatenation block into the string it evaluates
   * to. The literals hold apostrophes but never a double quote, so scanning
   * for `"..."` runs is exact; a miss throws, because an empty extraction is
   * the one way this check could pass while proving nothing.
   */
  const pyJoinedString = (name: string): string => {
    const block = PY.match(new RegExp(String.raw`^${name} = \(([\s\S]*?)\n\)`, "m"))?.[1];
    if (block === undefined) throw new Error(`${name} not found in history_tool.py`);
    const parts = [...block.matchAll(/"([^"]*)"/g)].map((m) => m[1]);
    if (parts.length === 0) throw new Error(`${name} matched but held no string literals`);
    return parts.join("");
  };

  it("tool name is the same literal in both builds", () => {
    const pyName = PY.match(/^FETCH_TOOL_NAME = "([^"]+)"/m)?.[1];
    expect(pyName, "FETCH_TOOL_NAME not found in history_tool.py").toBeDefined();
    expect(pyName).toBe(FETCH_TOOL_NAME);
  });

  it("tool description is the same prose in both builds", () => {
    expect(pyJoinedString("FETCH_TOOL_DESCRIPTION")).toBe(FETCH_TOOL_DESCRIPTION);
  });

  it("parameter description is the same prose in both builds", () => {
    expect(pyJoinedString("BEFORE_SEQUENCE_DESCRIPTION")).toBe(BEFORE_SEQUENCE_DESCRIPTION);
  });

  it("parameter schema is the same JSON in both builds", () => {
    const block = PY.match(
      /^FETCH_TOOL_PARAMETERS_SCHEMA: dict\[str, Any\] = (\{[\s\S]*?\n\})/m,
    )?.[1];
    if (block === undefined) throw new Error("FETCH_TOOL_PARAMETERS_SCHEMA not found in history_tool.py");
    const json = block
      .replace(/,(\s*[}\]])/g, "$1")
      .replace("BEFORE_SEQUENCE_DESCRIPTION", JSON.stringify(BEFORE_SEQUENCE_DESCRIPTION));
    expect(JSON.parse(json)).toEqual(FETCH_TOOL_PARAMETERS_SCHEMA);
  });
});
