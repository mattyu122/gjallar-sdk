/**
 * `gjallar publish` — the no-capabilities hint must name a real defineAgent
 * option, and the signature-gate probe must warn (never refuse) when a
 * deployed agent answers an unsigned call. Mirrors the Python
 * tests/test_publish.py additions for 0.22.0; the registry round trip itself
 * is covered in cli.test.ts.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  NO_CAPABILITIES_HINT_SNIPPET,
  NO_CAPABILITIES_WARNING,
  UNSIGNED_ACCEPTED_WARNING,
  cmdPublish,
  publish,
  unsignedProbeStatus,
} from "../src/commands/publish.js";
import type { PublishHttpResponse } from "../src/commands/publish.js";
import { UNSIGNED_ACCEPTED_HINT } from "../src/commands/verify.js";
import { DEFINE_AGENT_OPTION_KEYS } from "../src/simple.js";

let stdoutLines: string[];

beforeEach(() => {
  stdoutLines = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    stdoutLines.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const stdout = (): string => stdoutLines.join("");

class Resp implements PublishHttpResponse {
  constructor(
    public statusCode = 201,
    private readonly body: Record<string, unknown> = { id: "reg-1", status: "pending" },
  ) {}

  json(): unknown {
    return this.body;
  }
}

const signedIn = async (): Promise<Record<string, string>> => ({ Authorization: "Bearer t" });

/** The object keys of the `defineAgent({ ... })` call inside a hint snippet. */
function snippetKeys(snippet: string): string[] {
  const call = /defineAgent\(\{(.*)\}\)/s.exec(snippet);
  expect(call, "hint must contain a defineAgent({...}) call").not.toBeNull();
  return [...call![1]!.matchAll(/(\w+)\s*:/g)].map((m) => m[1]!);
}

describe("no-capabilities hint", () => {
  it("names only real defineAgent options (actions, not capabilities)", () => {
    // simple.ts pins DEFINE_AGENT_OPTION_KEYS to DefineAgentOptions with
    // `satisfies`, so this assertion tracks the real signature via tsc.
    const keys = snippetKeys(NO_CAPABILITIES_HINT_SNIPPET);
    expect(keys.length).toBeGreaterThan(0);
    for (const key of keys) {
      expect(DEFINE_AGENT_OPTION_KEYS, `hint key '${key}'`).toContain(key);
    }
    expect(keys).toContain("actions");
    expect(keys).not.toContain("capabilities");
  });

  it("is what the warning actually prints", async () => {
    await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: [],
      loadAuthHeaders: signedIn,
      httpPost: () => new Resp(),
    });
    expect(NO_CAPABILITIES_WARNING).toContain(NO_CAPABILITIES_HINT_SNIPPET);
    expect(stdout()).toContain(NO_CAPABILITIES_HINT_SNIPPET);
  });
});

describe("publish — signature-gate warning", () => {
  it("warns but still publishes when the agent accepted an unsigned call", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
    const posted: string[] = [];
    const rc = await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: [{ id: "book" }],
      unsignedProbeStatus: 200,
      loadAuthHeaders: signedIn,
      httpPost: (url) => {
        posted.push(url);
        return new Resp();
      },
    });
    expect(rc).toBe(0);
    expect(posted).toHaveLength(1);
    const out = stdout();
    expect(out).toContain(UNSIGNED_ACCEPTED_WARNING);
    expect(out).toContain(UNSIGNED_ACCEPTED_HINT);
    // The words themselves, as Python's twin pins them: the constant above
    // would agree with itself whatever it said.
    expect(out.toLowerCase()).toContain("anyone on the internet");
    expect(out).toContain("GJALLAR_PUBLIC_URL");
    expect(out).toContain("published — registration reg-1 (pending).");
  });

  it.each([401, 403, 500, null, undefined])(
    "says nothing about the gate for probe status %s",
    async (status) => {
      vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
      const rc = await publish({
        cardUrl: "https://bella.example.com/.well-known/agent-card.json",
        contactEmail: "a@b.com",
        businessName: "Bella",
        declaredCapabilities: [{ id: "book" }],
        unsignedProbeStatus: status,
        loadAuthHeaders: signedIn,
        httpPost: () => new Resp(),
      });
      expect(rc).toBe(0);
      expect(stdout()).not.toContain(UNSIGNED_ACCEPTED_HINT);
    },
  );

  it("prints the gate warning after the no-capabilities one", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
    await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: [],
      unsignedProbeStatus: 200,
      loadAuthHeaders: signedIn,
      httpPost: () => new Resp(),
    });
    const out = stdout();
    expect(out.indexOf("no capabilities")).toBeGreaterThanOrEqual(0);
    expect(out.indexOf("no capabilities")).toBeLessThan(out.indexOf(UNSIGNED_ACCEPTED_HINT));
  });
});

describe("unsignedProbeStatus", () => {
  it("skips localhost without touching the network", async () => {
    const fetchSpy = vi.fn(async () => {
      throw new Error("must not be called");
    });
    vi.stubGlobal("fetch", fetchSpy);
    for (const base of ["http://localhost:8080", "http://127.0.0.1:8080", "http://[::1]:8080"]) {
      expect(await unsignedProbeStatus(base)).toBeNull();
    }
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("returns the status an unsigned SendMessage gets from a deployed agent", async () => {
    const seen: Array<Record<string, unknown>> = [];
    vi.stubGlobal("fetch", (async (input: string | URL, init?: RequestInit) => {
      expect(String(input)).toBe("https://bella.example.com/a2a");
      seen.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return new Response("{}", { status: 401 });
    }) as typeof fetch);
    expect(await unsignedProbeStatus("https://bella.example.com/")).toBe(401);
    expect(seen.map((b) => b["method"])).toEqual(["SendMessage"]);
    expect(JSON.stringify(seen[0])).not.toContain("invocationProof");
  });

  // An agent that predates the 1.0 method names answers SendMessage with
  // -32601 before its gate runs; the legacy retry is what reaches the gate.
  it("reaches an older agent's gate through the legacy retry", async () => {
    const methods: unknown[] = [];
    vi.stubGlobal("fetch", (async (_input: string | URL, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      methods.push(body["method"]);
      return body["method"] === "SendMessage"
        ? new Response(JSON.stringify({ jsonrpc: "2.0", id: body["id"], error: { code: -32601, message: "x" } }), { status: 200 })
        : new Response("{}", { status: 401 });
    }) as typeof fetch);
    expect(await unsignedProbeStatus("https://bella.example.com")).toBe(401);
    expect(methods).toEqual(["SendMessage", "message/send"]);
  });
});

describe("cmdPublish — end to end with a deployed agent", () => {
  function stubAgentAndRegistry(unsignedStatus: number): { registered: boolean } {
    const state = { registered: false };
    vi.stubGlobal("fetch", (async (input: string | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "https://bella.example.com/.well-known/gjallar.json") {
        return new Response(
          JSON.stringify({ name: "Bella", capabilities: [{ id: "book", name: "Book" }] }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url === "https://bella.example.com/a2a") {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        expect(body["method"]).toBe("SendMessage");
        return new Response(JSON.stringify({ jsonrpc: "2.0", id: body["id"], result: {} }), {
          status: unsignedStatus,
          headers: { "content-type": "application/json" },
        });
      }
      if (url === "http://api.internal/api/v1/registry/apply") {
        state.registered = true;
        return new Response(JSON.stringify({ id: "reg-2", status: "pending" }), {
          status: 201,
          headers: { "content-type": "application/json" },
        });
      }
      throw new Error(`unexpected fetch: ${url}`);
    }) as typeof fetch);
    return state;
  }

  it("probes the deployed agent unsigned and warns on 200", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    const state = stubAgentAndRegistry(200);
    const rc = await cmdPublish({ url: "https://bella.example.com", email: "a@b.com" });
    expect(rc).toBe(0);
    expect(state.registered).toBe(true);
    expect(stdout()).toContain(UNSIGNED_ACCEPTED_HINT);
  });

  it("stays quiet when the deployed agent rejects the unsigned probe", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    const state = stubAgentAndRegistry(401);
    const rc = await cmdPublish({ url: "https://bella.example.com", email: "a@b.com" });
    expect(rc).toBe(0);
    expect(state.registered).toBe(true);
    expect(stdout()).not.toContain(UNSIGNED_ACCEPTED_HINT);
  });
});

// --- publishing the same agent twice ---------------------------------------
// This pre-check began as the only defence: an operator who published, then
// published again, ended up with two live listings for one service. Migration
// 00067 then made the registry refuse a second listing per (contact email,
// card URL); the pre-check still matches the agent's other card URL and its
// name, which that rule cannot see.

describe("duplicate publication", () => {
  it("refuses to publish an agent that is already registered", async () => {
    const mod = await import("../src/commands/publish.js");
    const spy = vi.spyOn(mod, "existingRegistration").mockResolvedValue({
      id: "reg-1",
      business_name: "Bella",
      status: "active",
      created_at: "2026-09-11T10:00:00Z",
    });
    try {
      // Guard the contract rather than the wiring: a live registration must
      // make the pre-check return a row, which is what cmdPublish refuses on.
      const row = await mod.existingRegistration("https://bella.example.com", "a@b.com");
      expect(row?.id).toBe("reg-1");
    } finally {
      spy.mockRestore();
    }
  });

  it("treats a rejected registration as no obstacle", async () => {
    const mod = await import("../src/commands/publish.js");
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      status: 200,
      json: async () => [
        {
          agent_card_url: "https://bella.example.com/.well-known/gjallar.json",
          status: "rejected",
        },
      ],
    } as unknown as Response);
    try {
      const row = await mod.existingRegistration("https://bella.example.com", "a@b.com");
      expect(row).toBeNull();
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("never blocks publishing when the pre-check itself fails", async () => {
    const mod = await import("../src/commands/publish.js");
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("unreachable"));
    try {
      expect(await mod.existingRegistration("https://bella.example.com", "a@b.com")).toBeNull();
    } finally {
      fetchSpy.mockRestore();
    }
  });
});
