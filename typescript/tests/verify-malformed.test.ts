/**
 * `gjallar verify` reports whatever the agent sends back; it never stops on it.
 * Mirrors the Python suite's `tests/test_verify_malformed.py` case by case: the
 * same inputs, the same lines.
 *
 * verify reads a stranger's infrastructure: a card, a reply or the URL itself
 * can be any JSON value or any text. Each is a FAIL of the one check it
 * breaks, and the other checks still run. Where the two CLIs still word a
 * line differently — a failed request named by fetch rather than httpx, a body
 * nested deeper than CPython can decode — the test says so and DESIGN.md
 * lists it.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { A2A_CARD_PATH, buildA2ACard } from "../src/a2aCard.js";
import type { AgentCard } from "../src/agent.js";
import { cmdVerify } from "../src/cli.js";
import {
  N_CARD,
  N_EVAL,
  N_GATE,
  N_HTTPS,
  N_ORIGIN,
  N_PROTO,
  N_REPLY,
  probeGate,
} from "../src/commands/verify.js";

let written: string[];

beforeEach(() => {
  written = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    written.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
  vi.spyOn(process.stderr, "write").mockImplementation((() => true) as typeof process.stderr.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const BASE = "http://localhost:8000";

// Nested past what CPython's json.loads can decode: about 1,000 levels on
// 3.11, 10,000 on 3.12 and 3.13, and on 3.14 whatever the C stack holds —
// about 47,000 on Linux, 116,000 on macOS. The Python suite's DEEP, the same
// input.
const DEEP = "[".repeat(1_000_000) + "]".repeat(1_000_000);

/** Printed lines, as stdout carries them. */
const lines = (): string[] => written.join("").split("\n");

/** One report line as verify prints it, the detail at column 56. */
function line(status: string, name: string, detail = ""): string {
  const head = `  [${status}] ${name}`;
  return detail ? `${head.padEnd(55)} ${detail}` : head;
}

const reported = (name: string): boolean => lines().some((l) => l.includes(`] ${name}`));

function card(invoke: unknown = `${BASE}/a2a`): Record<string, unknown> {
  return {
    gjallar: "1.0",
    agent_id: "test-agent",
    name: "Test",
    description: "Test agent",
    capabilities: [{ id: "x", name: "X" }],
    endpoints: { invoke },
    version: "1.0.0",
  };
}

/** A response whose body is exactly `body`: any JSON value, or none. */
const raw = (status: number, body: string): Response =>
  new Response(body, { status, headers: { "content-type": "application/json" } });

const REPLY = { jsonrpc: "2.0", id: "verify-msg", result: { artifacts: [{ parts: [{ text: "OK" }] }] } };
const EVALUATION = { jsonrpc: "2.0", id: "probe", result: { artifacts: [{ parts: [{ text: "{}" }] }] } };
const UNKNOWN = { jsonrpc: "2.0", id: "verify-unk", error: { code: -32601, message: "Method not found" } };
const REFUSAL = {
  jsonrpc: "2.0",
  id: "verify-unsigned",
  error: { code: -32001, message: "unsigned", data: { reason: "missing_proof" } },
};

interface Bodies {
  card?: string;
  reply?: string;
  evaluation?: string;
  unknown?: string;
}

/** A conformant strict agent, except for whichever raw body a test hands it. */
function agent(bodies: Bodies = {}): typeof fetch {
  const byRpcId: Record<string, string> = {
    "verify-msg": bodies.reply ?? JSON.stringify(REPLY),
    probe: bodies.evaluation ?? JSON.stringify(EVALUATION),
    "verify-unk": bodies.unknown ?? JSON.stringify(UNKNOWN),
  };
  return (async (input: string | URL, init?: RequestInit) => {
    if (String(input).endsWith("/.well-known/gjallar.json")) {
      return raw(200, bodies.card ?? JSON.stringify(card()));
    }
    // The A2A card, built from the good card so a test breaking gjallar.json
    // on purpose does not also break this one.
    if (String(input).endsWith(A2A_CARD_PATH)) {
      return raw(200, JSON.stringify(buildA2ACard(card() as unknown as AgentCard)));
    }
    const rpcId = String((JSON.parse(String(init?.body)) as { id?: unknown }).id);
    if (rpcId === "verify-unsigned") return raw(401, JSON.stringify(REFUSAL));
    return raw(200, byRpcId[rpcId] ?? "");
  }) as typeof fetch;
}

/** Verify `base` with every request answered by `fetchImpl` — or, with none,
 * by Node's own fetch, which refuses a URL it cannot parse before any network
 * access, as the bad-URL cases need. */
async function verify(fetchImpl?: typeof fetch, base = BASE): Promise<number> {
  if (fetchImpl !== undefined) vi.stubGlobal("fetch", fetchImpl);
  vi.spyOn(performance, "now").mockReturnValue(0);
  return cmdVerify({ url: base });
}

it("the mock agent passes verify", async () => {
  // The control every other test here departs from by one body.
  const rc = await verify(agent());
  expect(lines()).toContain("verify: no problems found · 8 ok, 0 failed");
  expect(rc).toBe(0);
});

describe("the card", () => {
  it("a card that is JSON null fails the card check", async () => {
    const rc = await verify(agent({ card: "null" }));
    expect(lines()).toContain(line("FAIL", N_CARD, "(missing endpoints.invoke)"));
    expect(lines()).not.toContain("  ready to publish");
    expect(rc).toBe(1);
  });

  it.each([
    "[1, 2]",
    '"a card"',
    "5",
    "true",
    '{"name": "no endpoints"}',
    '{"endpoints": null}',
    '{"endpoints": 5}',
    '{"endpoints": "invoke"}',
    '{"endpoints": ["invoke"]}',
  ])("a card of shape %s fails the card check and the rest still run", async (body) => {
    const rc = await verify(agent({ card: body }));
    expect(lines()).toContain(line("FAIL", N_CARD, "(missing endpoints.invoke)"));
    for (const name of [N_REPLY, N_EVAL, N_PROTO, N_HTTPS, N_GATE]) expect(reported(name)).toBe(true);
    expect(rc).toBe(1);
  });
});

describe("the reply to a real message", () => {
  it.each(["null", "[1]", '"text"', "7"])("a reply %s fails the reply check", async (body) => {
    const rc = await verify(agent({ reply: body }));
    expect(lines()).toContain(line("FAIL", N_REPLY, "response not JSON-RPC 2.0"));
    expect(reported(N_EVAL)).toBe(true);
    expect(rc).toBe(1);
  });

  it.each(['"boom"', "null", "5", "[]"])(
    "an error member %s fails the reply check",
    async (error) => {
      const rc = await verify(
        agent({ reply: `{"jsonrpc": "2.0", "id": "verify-msg", "error": ${error}}` }),
      );
      expect(lines()).toContain(line("FAIL", N_REPLY, "JSON-RPC error None: None"));
      expect(rc).toBe(1);
    },
  );
});

describe("the unknown method", () => {
  it.each([
    ["null", "None"],
    ["[1, 2]", "[1, 2]"],
    ['"text"', "'text'"],
    ['{"error": "boom"}', "{'error': 'boom'}"],
    ['{"jsonrpc": "2.0", "error": null}', "{'jsonrpc': '2.0', 'error': None}"],
  ])("a reply %s fails the protocol check", async (body, got) => {
    const rc = await verify(agent({ unknown: body }));
    expect(lines()).toContain(line("FAIL", N_PROTO, `got ${got}`));
    expect(rc).toBe(1);
  });
});

describe("a body CPython cannot decode", () => {
  it("is read here as the JSON it is (DESIGN.md: pip fails each check as not JSON)", async () => {
    const rc = await verify(agent({ card: DEEP, reply: DEEP, evaluation: DEEP, unknown: DEEP }));
    expect(lines()).toContain(line("FAIL", N_CARD, "(missing endpoints.invoke)"));
    expect(lines()).toContain(line("FAIL", N_REPLY, "response not JSON-RPC 2.0"));
    // JSON with no `error` member, so it passes here; pip and registration,
    // which cannot decode it, fail it.
    expect(lines()).toContain(line("PASS", N_EVAL));
    // Too deep to quote back, so the protocol check fails on the quoting.
    expect(lines().some((l) => l.startsWith(`  [FAIL] ${N_PROTO}`))).toBe(true);
    expect(rc).toBe(1);
  });

  it("a card whose invoke is nested that deep still gets every check", async () => {
    const deepInvoke = `{"endpoints": {"invoke": ${DEEP}}}`;
    const rc = await verify(agent({ card: deepInvoke }));
    expect(lines()).toContain(line("FAIL", N_ORIGIN, `card_url=${BASE} invoke=://`));
    expect(reported(N_GATE)).toBe(true);
    expect(rc).toBe(1);
  });
});

describe("a reply too deep to quote back", () => {
  it("is a FAIL of its check, named by the runtime's error (pip: RecursionError)", async () => {
    const nested = "[".repeat(200_000) + "]".repeat(200_000);
    const rc = await verify(
      agent({
        reply: `{"jsonrpc": "2.0", "id": "verify-msg", "error": {"code": ${nested}}}`,
        unknown: nested,
      }),
    );
    const overflow = "RangeError: Maximum call stack size exceeded";
    expect(lines()).toContain(line("FAIL", N_REPLY, overflow));
    expect(lines()).toContain(line("FAIL", N_PROTO, overflow));
    // The checks after them still ran.
    expect(lines()).toContain(line("PASS", N_HTTPS, "skipped — localhost"));
    expect(rc).toBe(1);
  });
});

describe("the invoke URL on the card", () => {
  it.each([
    // Python's urllib.parse raises on these; both CLIs read them as written.
    ["http://[::1/a2a", "http://[::1"],
    ["http://[not-an-ip]/a2a", "http://[not-an-ip]"],
    // Not a string at all: read as Python prints it, which names no origin —
    // a list holding the right URL included.
    [123, "://"],
    [null, "://"],
    [[`${BASE}/a2a`], "://"],
  ])("invoke %j fails the origin check", async (invoke, shown) => {
    const rc = await verify(agent({ card: JSON.stringify(card(invoke)) }));
    expect(lines()).toContain(line("FAIL", N_ORIGIN, `card_url=${BASE} invoke=${shown}`));
    expect(rc).toBe(1);
  });
});

describe("the URL verify was handed", () => {
  // Each request fails as fetch names it; pip's lines say "InvalidURL: …"
  // (DESIGN.md: a failed request is named by fetch, not httpx).
  it("a port that is not a number fails each call and still reports", async () => {
    const base = "http://localhost:abc";
    const rc = await verify(undefined, base);
    for (const name of [N_CARD, N_REPLY, N_EVAL, N_PROTO]) {
      expect(lines().some((l) => l.startsWith(line("FAIL", name, "TypeError: ")))).toBe(true);
    }
    expect(lines()).toContain(line("PASS", N_HTTPS, "skipped — localhost"));
    expect(lines()).toContain(line("FAIL", N_GATE, "agent unreachable"));
    expect(lines()).toContain(`  hint: nothing Gjallar-shaped is responding at ${base}.`);
    expect(rc).toBe(1);
  });

  it("an unbalanced bracket fails each call and still reports", async () => {
    const base = "http://[::1:8000";
    const rc = await verify(undefined, base);
    for (const name of [N_CARD, N_REPLY, N_EVAL, N_PROTO]) {
      expect(lines().some((l) => l.startsWith(line("FAIL", name, "TypeError: ")))).toBe(true);
    }
    // Its host, read as written, is "::1:8000": not localhost, and not https.
    expect(lines()).toContain(line("FAIL", N_HTTPS, "a remote agent must use https"));
    expect(lines()).toContain(line("FAIL", N_GATE, "agent unreachable"));
    expect(lines()).toContain(`  hint: nothing Gjallar-shaped is responding at ${base}.`);
    expect(rc).toBe(1);
  });

  it("a port out of range still gets the hint", async () => {
    const base = "http://localhost:99999";
    const rc = await verify(undefined, base);
    expect(lines()).toContain(`  hint: nothing Gjallar-shaped is responding at ${base}.`);
    expect(rc).toBe(1);
  });

  it("the gate probe reads a URL that cannot be sent as no response", async () => {
    // gjallar publish shares this probe, so it must not throw there either.
    const refuse = async (): Promise<Response> => {
      throw new TypeError("Failed to parse URL from http://localhost:abc/a2a");
    };
    expect(await probeGate("http://localhost:abc", refuse)).toEqual({ status: null, reason: null });
  });
});
