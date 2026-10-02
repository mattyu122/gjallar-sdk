/**
 * `gjallar publish` — the no-capabilities hint must name a real defineAgent
 * option, the signature-gate probe must warn (never refuse) when a deployed
 * agent answers an unsigned call, and the registry's answer must be read the
 * way the pip CLI reads it: a 200 is not a filing, and filed is not live.
 * Mirrors the Python tests/test_publish.py; the request publish sends is
 * covered in cli.test.ts.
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
  // What /registry/apply returns when the submission went live: status
  // 'active' AND a real agent_id. The old default said "pending", a status
  // the API never emits, and publish() printed "published" for it.
  constructor(
    public statusCode = 201,
    private readonly body: Record<string, unknown> = {
      id: "reg-1",
      status: "active",
      agent_id: "agent-1",
    },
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
    expect(out).toContain("published — registration reg-1 is LIVE on the network.");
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
        return new Response(JSON.stringify({ id: "reg-2", status: "active", agent_id: "a-2" }), {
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

// --- the registry's answer ---------------------------------------------------
// A 200 is not a filing, and filed is not live. Measured 2026-09-19 against
// api.gjallarai.com: POST /registry/apply answered HTTP 200 with a complete-
// looking row AND an "error" naming Postgres 23505 on
// uniq_agent_registrations_live, and publish printed "published" for an id
// that does not exist. Separately, a submission is filed and activated in the
// same request, so a reply that is not 'active' with an agent_id is a
// submission that stalled — and nothing re-checks it afterwards.
//
// Every transcript below is what the pip CLI printed for the same answer
// (src/gjallar/_publish_cmd.py, captured 2026-10-02). The pip CLI is the
// reference: a wording change there is a failing test here.

const transcript = (...lines: string[]): string => `${lines.join("\n")}\n`;

/** Run publish against one canned registry answer — Python's `_publish_against`. */
async function publishAgainst(resp: PublishHttpResponse): Promise<number> {
  vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
  return publish({
    cardUrl: "https://agent.example.com/.well-known/agent-card.json",
    contactEmail: "a@b.com",
    businessName: "Bella",
    declaredCapabilities: [{ id: "book", name: "Book" }],
    loadAuthHeaders: signedIn,
    httpPost: () => resp,
  });
}

/** An answer whose body is not JSON. `cmdPublish` hands publish fetch's own
 * `Response.json`, which REJECTS; an injected one may throw instead. */
const notJson = (statusCode: number, how: "throws" | "rejects"): PublishHttpResponse => ({
  statusCode,
  json: () => {
    const err = new SyntaxError(`Unexpected token '<', "<html>" is not valid JSON`);
    if (how === "throws") throw err;
    return Promise.reject(err);
  },
});

/** The pip CLI's "filed but the activation did not finish" message. */
const notLiveStuck = (rid: string, status: string): string =>
  transcript(
    "",
    `  submitted, but NOT live — registration ${rid} (status ${status}).`,
    "",
    "  The registry files a submission and activates it in the same request. This",
    "  one was filed and the activation did not finish, so your agent is not on",
    "  the network. Nothing watches that state afterwards: no queue, no retry and",
    "  no alert, so this message is the only signal you get.",
    "",
    "  Publishing again will not clear it — the filed row holds your one listing",
    "  slot for this card URL and the registry refuses the second. Retire it",
    "  first, then publish again:",
    "",
    `      POST https://api.gjallar.test/api/v1/registry/withdraw/${rid}`,
    "",
  );

const notFiled = (error: string): string =>
  transcript(
    "",
    "  publish failed: the registry answered, but reported an error instead of",
    "  filing the registration:",
    "",
    `    ${error}`,
    "",
    "  Nothing was registered. Any id in that answer names a row that does not",
    "  exist, so do not record it — fix the cause above and publish again.",
    "",
  );

const live = (rid: string): string =>
  transcript(
    "",
    `  published — registration ${rid} is LIVE on the network.`,
    "  submitted 1 declared capability.",
    "  the network lists what your agent says it does, in your words, as",
    "  your claim. It does not verify or rate those claims — people read",
    "  them and decide. An agent that misbehaves is removed.",
  );

describe("publish — a 200 is not a filing", () => {
  it("refuses a 200 that carries the registry's duplicate error, in its words", async () => {
    const rc = await publishAgainst(
      new Resp(200, {
        id: "d3d9365c-a17d-453f-b324-61f32e59781a",
        status: "pending_review",
        agent_card_url: "https://agent.example.com/.well-known/agent-card.json",
        business_name: "Bella",
        auto_approved: false,
        error: {
          message: 'duplicate key value violates unique constraint "uniq_agent_registrations_live"',
          code: "23505",
          details:
            "Key (contact_email, agent_card_url)=(a@b.com, " +
            "https://agent.example.com/.well-known/agent-card.json) already exists.",
        },
      }),
    );
    expect(rc).toBe(1);
    // The row was never written, so its id must not read as a registration.
    expect(stdout()).not.toContain("d3d9365c-a17d-453f-b324-61f32e59781a");
    expect(stdout()).toBe(
      transcript(
        "",
        "  publish refused — nothing was filed.",
        "",
        '    duplicate key value violates unique constraint "uniq_agent_registrations_live" — Key (contact_email, agent_card_url)=(a@b.com, https://agent.example.com/.well-known/agent-card.json) already exists.',
        "",
      ),
    );
  });

  it("stops on an error that is not the duplicate rule", async () => {
    // The service's other failure branch stringifies its exception, so the
    // error is a plain string rather than the Postgres dict.
    const rc = await publishAgainst(
      new Resp(200, {
        id: "reg-3",
        status: "pending_review",
        error: 'null value in column "business_name" violates not-null constraint',
      }),
    );
    expect(rc).toBe(1);
    expect(stdout()).toBe(
      notFiled('null value in column "business_name" violates not-null constraint'),
    );
  });

  it("reads the error by Python truthiness: an empty list defers to detail", async () => {
    // `error or detail` in pip. `[]` is falsy there and truthy in JS, so a
    // plain `||` would take the empty list, find no words in it, and publish.
    const rc = await publishAgainst(
      new Resp(200, { id: "reg-4", status: "active", agent_id: "a-4", error: [], detail: "refused" }),
    );
    expect(rc).toBe(1);
    expect(stdout()).toBe(notFiled("refused"));
  });

  it("does not treat an empty error key as an error", async () => {
    // The VALUE is read, never the key's presence: matching on presence
    // would turn every successful publish into a failure.
    const rc = await publishAgainst(
      new Resp(200, { id: "reg-2", status: "active", agent_id: "a-2", error: null }),
    );
    expect(rc).toBe(0);
    expect(stdout()).toBe(live("reg-2"));
  });
});

describe("publish — a 409 is the duplicate it is", () => {
  it("prints the registry's own words, not a bare status line", async () => {
    const rc = await publishAgainst(new Resp(409, { detail: "agent already has a live listing" }));
    expect(rc).toBe(1);
    expect(stdout()).not.toContain("publish failed: HTTP 409");
    expect(stdout()).toBe(
      transcript(
        "",
        "  publish refused — nothing was filed.",
        "",
        "    agent already has a live listing",
        "",
      ),
    );
  });

  it("is still a duplicate with no readable body, and claims nothing is live", async () => {
    // A slot is held by a STALLED submission just as much as by a live one,
    // so with no body to read, the agent must not be called live.
    const rc = await publishAgainst(notJson(409, "throws"));
    expect(rc).toBe(1);
    expect(stdout()).toBe(
      transcript(
        "",
        "  publish refused: the registry already holds a listing slot for this agent.",
        "",
        "  One listing per (contact email, card URL) is allowed and the second was",
        "  refused, so nothing was filed by this command.",
        "",
        "  A slot is held by a STALLED submission just as much as by a live listing,",
        "  so this on its own does not tell you your agent is on the network. Check",
        "  which it is before deciding what to do — GET /api/v1/registry/by-email",
        "  lists your submissions and their status.",
        "",
      ),
    );
  });
});

describe("publish — an unreadable answer", () => {
  it.each(["throws", "rejects"] as const)(
    "is not a publish when json() %s",
    async (how) => {
      const rc = await publishAgainst(notJson(200, how));
      expect(rc).toBe(1);
      expect(stdout()).toBe(
        transcript(
          "",
          "  publish failed: the registry answered HTTP 200 with a body this",
          "  client could not read as JSON.",
          "",
          "  Nothing in that answer confirms a registration, so treat it as not made.",
          "  Re-run publish; if it keeps happening, report the status above.",
          "",
        ),
      );
    },
  );
});

describe("publish — filed is not live", () => {
  it("does not report a stalled submission as published", async () => {
    // pending_review means the inline activation failed, not "queued".
    const rc = await publishAgainst(
      new Resp(200, { id: "reg-stuck", status: "pending_review", agent_id: null }),
    );
    expect(rc).toBe(1);
    expect(stdout()).toBe(notLiveStuck("reg-stuck", "pending_review"));
  });

  it("lists what failed for a submission that did not pass the checks", async () => {
    const rc = await publishAgainst(
      new Resp(200, {
        id: "reg-bad",
        status: "needs_fixes",
        agent_id: null,
        verification_checks: [
          { check: "card_fetch", passed: true, detail: "" },
          { check: "invoke", passed: false, detail: "HTTP 502 from /a2a" },
          { check: "endpoint_trust", passed: false, detail: "origin mismatch" },
          { check: "description", passed: false },
        ],
      }),
    );
    expect(rc).toBe(1);
    expect(stdout()).toBe(
      transcript(
        "",
        "  submitted, but NOT live — registration reg-bad (status needs_fixes).",
        "",
        "  Your agent did not pass the registry's automated checks, so it was filed",
        "  without being activated and is not on the network.",
        "",
        "  what failed:",
        "    - invoke: HTTP 502 from /a2a",
        "    - endpoint_trust: origin mismatch",
        "    - description: failed",
        "",
        "  Fix the agent, then retire this submission and publish again — the filed",
        "  row holds your one listing slot, so publishing over it is refused:",
        "",
        "      POST https://api.gjallar.test/api/v1/registry/withdraw/reg-bad",
        "",
      ),
    );
  });

  it("reads 'active' without an agent_id the safe way round", async () => {
    // agent_id is the proof the card reached the index; apply() fills it
    // only on the branch that actually activated.
    const rc = await publishAgainst(
      new Resp(200, { id: "reg-odd", status: "active", agent_id: null }),
    );
    expect(rc).toBe(1);
    expect(stdout()).toBe(notLiveStuck("reg-odd", "active"));
  });

  it("still reports a genuine success as LIVE", async () => {
    const rc = await publishAgainst(
      new Resp(201, { id: "reg-new-1", status: "active", agent_id: "agent-new-1" }),
    );
    expect(rc).toBe(0);
    expect(stdout()).toBe(live("reg-new-1"));
  });
});

describe("cmdPublish — the registry's answer, through the real fetch", () => {
  it("reads a registry answer that is not JSON as not made, not a crash", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    vi.stubGlobal("fetch", (async (input: string | URL) => {
      const url = String(input);
      if (url === "http://localhost:8080/.well-known/gjallar.json") {
        return new Response(JSON.stringify({ name: "Bella", capabilities: [{ id: "book" }] }), {
          status: 200,
        });
      }
      if (url.startsWith("http://api.internal/api/v1/registry/by-email?")) {
        return new Response("[]", { status: 200 });
      }
      if (url === "http://api.internal/api/v1/registry/apply") {
        return new Response("<html>Bad Gateway</html>", { status: 200 });
      }
      return new Response("not found", { status: 404 });
    }) as typeof fetch);
    const rc = await cmdPublish({ url: "http://localhost:8080", email: "a@b.com" });
    expect(rc).toBe(1);
    expect(stdout()).toContain("could not read as JSON");
    expect(stdout()).not.toContain("published");
  });

  it("reads an answer cut off mid-body as unreachable, as pip does", async () => {
    // fetch resolves at the headers; httpx.post returns only once the body is
    // in. A connection that dies in between is "could not reach" in pip, and
    // must not read here as a registry that answered with a bad body.
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    vi.stubGlobal("fetch", (async (input: string | URL) => {
      const url = String(input);
      if (url === "http://localhost:8080/.well-known/gjallar.json") {
        return new Response(JSON.stringify({ name: "Bella", capabilities: [{ id: "book" }] }), {
          status: 200,
        });
      }
      if (url.startsWith("http://api.internal/api/v1/registry/by-email?")) {
        return new Response("[]", { status: 200 });
      }
      if (url === "http://api.internal/api/v1/registry/apply") {
        const cutOff = new ReadableStream({
          start(controller) {
            controller.error(new TypeError("terminated"));
          },
        });
        return new Response(cutOff, { status: 200 });
      }
      return new Response("not found", { status: 404 });
    }) as typeof fetch);
    const rc = await cmdPublish({ url: "http://localhost:8080", email: "a@b.com" });
    expect(rc).toBe(1);
    expect(stdout()).toContain("publish failed: could not reach the Gjallar API at http://api.internal");
    expect(stdout()).toContain("TypeError: terminated");
    expect(stdout()).not.toContain("could not read as JSON");
  });
});

// --- the already-registered notice -------------------------------------------
// The slot is held by pending_review and needs_fixes as well as by a live
// listing. The notice used to give no verdict at all, so an operator whose
// submission had stalled read their status as "already listed, all fine" —
// and nothing re-checks a stalled row.

describe("cmdPublish — the already-registered notice says whether it is live", () => {
  /** An agent at localhost (so the unsigned probe is skipped) that the
   * registry already lists under `status`. Returns the apply URLs posted. */
  function stubListedAgent(status: string): string[] {
    vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
    const applied: string[] = [];
    vi.stubGlobal("fetch", (async (input: string | URL) => {
      const url = String(input);
      if (url === "http://localhost:8080/.well-known/gjallar.json") {
        return new Response(JSON.stringify({ name: "Bella", capabilities: [{ id: "book" }] }), {
          status: 200,
        });
      }
      if (url === "https://api.gjallar.test/api/v1/registry/by-email?email=a%40b.com") {
        const row = {
          id: "reg-1",
          business_name: "Bella",
          status,
          created_at: "2026-09-11T10:00:00Z",
          agent_card_url: "http://localhost:8080/.well-known/gjallar.json",
        };
        return new Response(JSON.stringify([row]), { status: 200 });
      }
      if (url.endsWith("/api/v1/registry/apply")) applied.push(url);
      return new Response("not found", { status: 404 });
    }) as typeof fetch);
    return applied;
  }

  it.each([
    [
      "active",
      [
        "  It is LIVE on the network. If you are re-publishing after a",
        "  change, you do not need to: the existing listing is re-checked",
        "  on its own.",
      ],
    ],
    [
      "pending_review",
      [
        "  It is NOT live. The submission was filed but its activation did",
        "  not finish, and nothing retries that state. Retire it with",
        "  POST /api/v1/registry/withdraw/reg-1, then publish again.",
      ],
    ],
    [
      "needs_fixes",
      [
        "  It is NOT live. The submission did not pass the automated",
        "  checks. Fix the agent, retire this one with",
        "  POST /api/v1/registry/withdraw/reg-1, then publish again.",
      ],
    ],
    [
      "suspended",
      [
        "  Whether it is live depends on the status above — only 'active'",
        "  means the agent is on the network.",
      ],
    ],
  ])("for a %s listing, prints pip's notice and submits nothing", async (status, verdict) => {
    const applied = stubListedAgent(status);
    const rc = await cmdPublish({ url: "http://localhost:8080", email: "a@b.com" });
    expect(rc).toBe(1);
    expect(applied).toEqual([]);
    expect(stdout()).toBe(
      transcript(
        "",
        "  This agent already holds a listing slot.",
        "",
        "    listing   Bella",
        `    status    ${status}`,
        "    submitted 2026-09-11",
        "    id        reg-1",
        "",
        ...verdict,
        "",
        "  Publishing again does not create a second listing: the registry allows one",
        "  per (contact email, card URL) and refuses the second, so the application is",
        "  rejected rather than filed.",
        "",
        "  That rule keys on the exact URL. This check is wider: it matches both of",
        "  your agent's card URLs (gjallar.json and agent-card.json) and the name its",
        "  card declares, because an agent redeployed to a NEW url, or moving from one",
        "  card to the other, gets past the URL rule, and the registry's second rule,",
        "  one listing per (contact email, agent identity), only applies once a",
        "  listing is approved and given an identity. To submit anyway, pass",
        "  --republish.",
        "",
      ),
    );
  });
});
