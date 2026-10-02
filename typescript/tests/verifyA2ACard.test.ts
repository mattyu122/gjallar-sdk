/**
 * `gjallar verify`'s A2A discovery card check — mirrors the Python suite
 * `tests/test_verify_a2a_card.py`.
 *
 * The agent should serve `/.well-known/agent-card.json` so standard A2A
 * clients can find it, and the card should carry every field A2A 1.0
 * requires. `gjallar publish` submits that card when it passes and falls back
 * to gjallar.json when it does not (0.32.0), so the check WARNs and never
 * FAILs: a missing A2A card is worth a look, not a reason to stop.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { A2A_CARD_PATH, buildA2ACard } from "../src/a2aCard.js";
import type { AgentCard } from "../src/agent.js";
import { CARD_FAIL_S } from "../src/cli-shared.js";
import {
  A2A_CARD_MISSING_HINT,
  N_A2A_CARD,
  a2aCardVerdict,
} from "../src/commands/verify-a2a-card.js";
import type { CardGet } from "../src/commands/verify-a2a-card.js";
import { N_CARD, N_GATE, N_HTTPS, N_ORIGIN, cmdVerify } from "../src/commands/verify.js";
import { buildAgent } from "../src/simple.js";
import { createGjallarApp } from "../src/server.js";
import { once } from "node:events";
import type { AddressInfo } from "node:net";

const BASE = "https://verify.example.com";
const TIMEOUT_MS = (CARD_FAIL_S + 1) * 1000;

let written: string[];

beforeEach(() => {
  written = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    written.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const out = (): string => written.join("");

function gjallarCard(): AgentCard {
  return {
    gjallar: "1.0",
    agent_id: "test-agent",
    name: "Test",
    description: "Test agent",
    capabilities: [{ id: "x", name: "X" }],
    endpoints: { invoke: `${BASE}/a2a` },
    version: "1.0.0",
  } as unknown as AgentCard;
}

const json = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const verdict = (response: Response): Promise<[string, string]> =>
  a2aCardVerdict(BASE, { timeoutMs: TIMEOUT_MS, httpGet: async () => response });

// --- the verdict -------------------------------------------------------------

describe("a2aCardVerdict", () => {
  // verify finds a failed gjallar.json fetch by the substring "agent card
  // loads"; this check's name must never match it.
  it("has a name that cannot be mistaken for the card check", () => {
    expect(N_A2A_CARD).toBe("A2A discovery card");
    expect(N_A2A_CARD).not.toContain(N_CARD);
  });

  it("passes a complete card", async () => {
    expect(await verdict(json(200, buildA2ACard(gjallarCard())))).toEqual(["PASS", ""]);
  });

  it("fetches the A2A path, on the budget it is handed", async () => {
    const seen: Array<[string, number]> = [];
    const httpGet: CardGet = async (url, timeoutMs) => {
      seen.push([url, timeoutMs]);
      return new Response(null, { status: 404 });
    };
    await a2aCardVerdict(`${BASE}/`, { timeoutMs: TIMEOUT_MS, httpGet });
    expect(seen).toEqual([[`${BASE}${A2A_CARD_PATH}`, TIMEOUT_MS]]);
  });

  it("fetches with fetch itself when no transport is handed in", async () => {
    const calls: Array<[string, RequestInit | undefined]> = [];
    vi.stubGlobal("fetch", (async (input: string | URL, init?: RequestInit) => {
      calls.push([String(input), init]);
      return new Response(null, { status: 404 });
    }) as typeof fetch);
    const timeouts = vi.spyOn(AbortSignal, "timeout");
    await a2aCardVerdict(BASE, { timeoutMs: TIMEOUT_MS });
    expect(calls.map(([url]) => url)).toEqual([`${BASE}${A2A_CARD_PATH}`]);
    expect(timeouts).toHaveBeenCalledWith(TIMEOUT_MS);
  });

  it("warns about a missing card, and says so", async () => {
    const [status, detail] = await verdict(json(404, { detail: "Not Found" }));
    expect(status).toBe("WARN");
    expect(detail).toBe("not served (404): standard A2A clients cannot discover this agent");
    expect(A2A_CARD_MISSING_HINT).toBe(detail);
  });

  it.each([301, 401, 500, 503])("warns about any other status, naming it (%s)", async (code) => {
    expect(await verdict(new Response(null, { status: code }))).toEqual(["WARN", `status ${code}`]);
  });

  // The parser's own words follow "invalid JSON: ", and those are V8's here,
  // CPython's in pip — DESIGN.md lists it.
  it.each(["<html>", "", "{"])("warns about a body that is not JSON (%j)", async (body) => {
    const [status, detail] = await verdict(new Response(body, { status: 200 }));
    expect(status).toBe("WARN");
    expect(detail.startsWith("invalid JSON: ")).toBe(true);
    expect(detail).not.toContain("SyntaxError");
  });

  it("warns, naming the error, when no response comes back", async () => {
    const refused = new TypeError("fetch failed");
    (refused as { cause?: unknown }).cause = new Error("connect ECONNREFUSED 127.0.0.1:443");
    for (const exc of [refused, new DOMException("The operation was aborted due to timeout", "TimeoutError")]) {
      const [status, detail] = await a2aCardVerdict(BASE, {
        timeoutMs: TIMEOUT_MS,
        httpGet: async () => {
          throw exc;
        },
      });
      expect(status).toBe("WARN");
      expect(detail).toContain(exc.constructor.name);
    }
  });

  it("warns, naming the error, when the body breaks off", async () => {
    const broken = {
      status: 200,
      text: async (): Promise<string> => {
        throw new TypeError("terminated");
      },
    } as unknown as Response;
    expect(await verdict(broken)).toEqual(["WARN", "TypeError: terminated"]);
  });

  it("warns about an incomplete card with its first problem, and how many follow", async () => {
    const card = { ...buildA2ACard(gjallarCard()), skills: [], defaultInputModes: [] };
    expect(await verdict(json(200, card))).toEqual([
      "WARN",
      "defaultInputModes is missing or empty (and 1 more)",
    ]);
  });

  it("reports a single problem alone", async () => {
    const card = { ...buildA2ACard(gjallarCard()), skills: [] };
    expect(await verdict(json(200, card))).toEqual(["WARN", "skills is missing or empty"]);
  });

  // Built by this SDK from a gjallar card with no capabilities: no skill is
  // invented, so the card is incomplete and says so.
  it("warns about the card of an agent that declares no capability", async () => {
    const card = buildA2ACard({ ...gjallarCard(), capabilities: [] });
    expect(await verdict(json(200, card))).toEqual(["WARN", "skills is missing or empty"]);
  });

  it.each(["null", "[]", '"card"', "{}"])("warns about JSON that is no card at all (%s)", async (body) => {
    const [status, detail] = await verdict(new Response(body, { status: 200 }));
    expect(status).toBe("WARN");
    expect(detail).toBeTruthy();
  });
});

// --- inside cmdVerify ---------------------------------------------------------

interface A2AKnob {
  status?: number;
  /** The body served at the A2A path; the conformant card when absent. */
  body?: unknown;
}

/** A conformant strict agent whose A2A card is a knob. */
function agent(a2a: A2AKnob = {}, cardStatus = 200): typeof fetch {
  const reply = { jsonrpc: "2.0", id: "_", result: { artifacts: [{ parts: [{ text: "OK" }] }] } };
  return (async (input: string | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (path === "/.well-known/gjallar.json") {
      return cardStatus === 200 ? json(200, gjallarCard()) : new Response(null, { status: cardStatus });
    }
    if (path === A2A_CARD_PATH) {
      return json(a2a.status ?? 200, "body" in a2a ? a2a.body : buildA2ACard(gjallarCard()));
    }
    if (path !== "/a2a") return json(404, { detail: "Not Found" });
    const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
    if (body["id"] === "verify-unsigned") {
      const refusal = { code: -32001, message: "no proof", data: { reason: "missing_proof" } };
      return json(401, { jsonrpc: "2.0", error: refusal });
    }
    if (body["method"] === "SendMessage" || body["method"] === "message/send") return json(200, reply);
    return json(200, { jsonrpc: "2.0", error: { code: -32601 } });
  }) as typeof fetch;
}

async function verify(fetchImpl: typeof fetch): Promise<number> {
  vi.stubGlobal("fetch", fetchImpl);
  return cmdVerify({ url: BASE });
}

/** The check names in the order verify printed them. */
const names = (): string[] =>
  out()
    .split("\n")
    .filter((l) => /^ {2}\[[A-Z]{4}\] /.test(l))
    .map((l) => l.slice("  [PASS] ".length).split(/ {2,}/)[0]!);

const lineFor = (name: string): string => out().split("\n").find((l) => l.includes(`] ${name}`)) ?? "";

describe("cmdVerify — the A2A discovery card", () => {
  it("finds no problems with an agent serving its A2A card", async () => {
    const rc = await verify(agent());
    expect(out()).toContain(`[PASS] ${N_A2A_CARD}`);
    expect(out()).toContain("verify: no problems found · 8 ok, 0 failed");
    expect(out().split("\n")).toContain(`      ${BASE}${A2A_CARD_PATH}`); // publish submits this card
    expect(rc).toBe(0);
  });

  it("calls a missing A2A card worth a look, never a failure, and still offers publishing", async () => {
    const rc = await verify(agent({ status: 404, body: { detail: "Not Found" } }));
    expect(lineFor(N_A2A_CARD).trim().startsWith("[WARN]")).toBe(true);
    expect(lineFor(N_A2A_CARD)).toContain("404");
    expect(out()).toContain("verify: worth a look · 7 ok, 1 worth a look, 0 failed");
    expect(out().split("\n")).toContain("  ready to publish");
    expect(out().split("\n")).toContain(`      ${BASE}/.well-known/gjallar.json`); // publish falls back
    expect(rc).toBe(0);
  });

  it("calls an incomplete A2A card worth a look, and names the problem", async () => {
    const { skills: _dropped, ...card } = buildA2ACard(gjallarCard());
    const rc = await verify(agent({ body: card }));
    expect(lineFor(N_A2A_CARD).trim().startsWith("[WARN]")).toBe(true);
    expect(lineFor(N_A2A_CARD)).toContain("skills");
    expect(out().split("\n")).toContain(`      ${BASE}/.well-known/gjallar.json`); // publish falls back
    expect(rc).toBe(0);
  });

  it("sits between the origin line and the signature gate", async () => {
    await verify(agent());
    const at = names().indexOf(N_A2A_CARD);
    expect(names()[at - 1]).toBe(N_ORIGIN);
    expect(names()[at + 1]).toBe(N_GATE);
  });

  it("still runs when the gjallar card fails, right after the HTTPS line", async () => {
    const rc = await verify(agent({}, 500));
    const at = names().indexOf(N_A2A_CARD);
    expect(names()[at - 1]).toBe(N_HTTPS);
    expect(out()).toContain(`[PASS] ${N_A2A_CARD}`);
    expect(rc).toBe(1); // the gjallar.json failure alone decides the exit code
  });

  it("fetches on the gjallar card's budget", async () => {
    const timeouts = vi.spyOn(AbortSignal, "timeout");
    await verify(agent());
    expect(timeouts.mock.calls.filter(([ms]) => ms === TIMEOUT_MS)).toHaveLength(2);
  });

  // Worth a look, never a failure: the gjallar card check reads only the
  // invoke URL, and publishing is still offered.
  it("warns, and still passes, a real SDK agent that declares no capability", async () => {
    const server = createGjallarApp(buildAgent({ name: "Bella", handler: () => "ok" })).listen(0, "127.0.0.1");
    await once(server, "listening");
    const { port } = server.address() as AddressInfo;
    let rc: number;
    try {
      rc = await cmdVerify({ url: `http://127.0.0.1:${port}` });
    } finally {
      server.closeAllConnections();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
    const head = `  [WARN] ${N_A2A_CARD}`;
    expect(lineFor(N_A2A_CARD)).toBe(`${head.padEnd(55)} skills is missing or empty`);
    expect(out()).not.toContain("[FAIL]");
    expect(out().split("\n")).toContain("  ready to publish");
    // skills: [] is incomplete, so publish submits gjallar.json; so does the footer.
    expect(out().split("\n")).toContain(`      http://127.0.0.1:${port}/.well-known/gjallar.json`);
    expect(rc).toBe(0);
  });

  it("passes the card a real SDK agent serves", async () => {
    const server = createGjallarApp(
      buildAgent({ name: "Bella", capabilities: ["reservations"], handler: () => "ok" }),
    ).listen(0, "127.0.0.1");
    await once(server, "listening");
    const { port } = server.address() as AddressInfo;
    try {
      await cmdVerify({ url: `http://127.0.0.1:${port}` });
    } finally {
      server.closeAllConnections();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
    expect(out()).toContain(`[PASS] ${N_A2A_CARD}`);
  });
});
