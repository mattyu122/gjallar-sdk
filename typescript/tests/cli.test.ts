/**
 * CLI tests — mirrors the Python suite `tests/test_publish.py` and locks the
 * `gjallar verify` check table + hints.
 *
 * The probe-gate suites (`publish > gates on a failing probe`, the whole
 * `resolveSpecs` block) went with `Probe` in 0.20.0. Publish now informs
 * rather than vetoes, so the replacement asserts it PROCEEDS.
 */

import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  cmdPublish,
  cmdVerify,
  main,
  publish,
} from "../src/cli.js";
import type { PublishHttpResponse } from "../src/cli.js";
import { A2A_CARD_PATH, buildA2ACard } from "../src/a2aCard.js";
import type { AgentCard } from "../src/agent.js";

// --- output capture ----------------------------------------------------------

let stdoutLines: string[];
let stderrLines: string[];

beforeEach(() => {
  stdoutLines = [];
  stderrLines = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    stdoutLines.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
  vi.spyOn(process.stderr, "write").mockImplementation(((chunk: unknown) => {
    stderrLines.push(String(chunk));
    return true;
  }) as typeof process.stderr.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const stdout = (): string => stdoutLines.join("");
const stderr = (): string => stderrLines.join("");

// --- publish (mirror of tests/test_publish.py) -------------------------------

class Resp implements PublishHttpResponse {
  statusCode: number;
  private readonly body: Record<string, unknown>;

  constructor(code = 200, body?: Record<string, unknown>) {
    this.statusCode = code;
    // A live answer: status 'active' AND an agent_id. It names the row
    // "registration_id" to keep the fallback publish reads it by covered.
    this.body = body ?? { registration_id: "reg-1", status: "active", agent_id: "agent-1" };
  }

  json(): unknown {
    return this.body;
  }
}

const CAPS = [{ id: "book", name: "Book" }];

describe("publish", () => {
  it("registers the declared capabilities (exact payload, GJALLAR_API_BASE honored)", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
    const posted: Array<[string, Record<string, unknown>, Record<string, string>]> = [];
    const rc = await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: CAPS,
      loadAuthHeaders: async () => ({ Authorization: "Bearer tok-123" }),
      httpPost: (url, { json, headers }) => {
        posted.push([url, json, headers]);
        return new Resp();
      },
    });
    expect(rc).toBe(0);
    const [url, body, headers] = posted[0]!;
    expect(url).toBe("https://api.gjallar.test/api/v1/registry/apply");
    expect(headers).toEqual({ Authorization: "Bearer tok-123" });
    expect(body).toEqual({
      agent_card_url: "https://bella.example.com/.well-known/agent-card.json",
      contact_email: "a@b.com",
      business_name: "Bella",
    });
    expect(stdout()).toContain("published — registration reg-1 is LIVE on the network.");
  });

  it("proceeds when no capabilities are declared", async () => {
    // The 0.20.0 behaviour change. The agent is undiscoverable and we say so,
    // but whether to publish anyway is the operator's call.
    vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
    const posted: string[] = [];
    const rc = await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: [],
      loadAuthHeaders: async () => ({ Authorization: "Bearer tok-123" }),
      httpPost: (url) => {
        posted.push(url);
        return new Resp();
      },
    });
    expect(rc).toBe(0);
    expect(posted).toHaveLength(1);
    expect(stdout().toLowerCase()).toContain("warning");
    expect(stdout().toLowerCase()).toContain("no capabilities");
  });

  it("never claims anything is verified", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
    await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: CAPS,
      loadAuthHeaders: async () => ({ Authorization: "Bearer tok-123" }),
      httpPost: () => new Resp(),
    });
    const out = stdout().toLowerCase();
    expect(out).toContain("published");
    expect(out).not.toContain("verified");
    expect(out).toContain("does not verify");
  });

  it("refuses without a token and never reaches the network", async () => {
    // /registry/apply requires auth; an unauthenticated request would just
    // burn a round-trip to be told so.
    const posted: string[] = [];
    const rc = await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: CAPS,
      loadAuthHeaders: async () => null,   // not signed in
      httpPost: (url) => {
        posted.push(url);
        return new Resp();
      },
    });
    expect(rc).toBe(1);
    expect(posted).toEqual([]);
  });

  it("returns 1 on an HTTP error from the registry", async () => {
    // Needs a token, or this returns 1 at the token gate and never reaches
    // the HTTP branch it is named for.
    const rc = await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: CAPS,
      loadAuthHeaders: async () => ({ Authorization: "Bearer tok-123" }),
      httpPost: () => new Resp(500),
    });
    expect(rc).toBe(1);
    expect(stdout()).toContain("publish failed: HTTP 500");
  });

  it("names the resolved URL when the registry is unreachable", async () => {
    // The A2 bug in TS form: publish carried its own apiBase() reading only
    // GJALLAR_API_BASE, so GJALLAR_ENV silently did nothing here.
    vi.stubEnv("GJALLAR_API_BASE", "");
    vi.stubEnv("GJALLAR_ENV", "development");
    const rc = await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: CAPS,
      loadAuthHeaders: async () => ({ Authorization: "Bearer tok-123" }),
      httpPost: () => {
        throw new Error("connect ECONNREFUSED");
      },
    });
    expect(rc).toBe(1);
    expect(stdout()).toContain("http://localhost:8000");
    expect(stdout()).toContain("GJALLAR_API_BASE");
  });

  it("uses the shared resolver, defaulting to production", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "");
    vi.stubEnv("GJALLAR_ENV", "");
    const posted: string[] = [];
    await publish({
      cardUrl: "https://bella.example.com/.well-known/agent-card.json",
      contactEmail: "a@b.com",
      businessName: "Bella",
      declaredCapabilities: CAPS,
      loadAuthHeaders: async () => ({ Authorization: "Bearer tok-123" }),
      httpPost: (url) => {
        posted.push(url);
        return new Resp();
      },
    });
    expect(posted[0]).toBe("https://api.gjallarai.com/api/v1/registry/apply");
  });
});

// --- cmdPublish end-to-end (stubbed fetch, real credentials on disk) --------

describe("cmdPublish", () => {
  const tmpDirs: string[] = [];
  afterEach(() => {
    for (const d of tmpDirs.splice(0)) rmSync(d, { recursive: true, force: true });
  });

  /** Write real `gjallar login` credentials to a temp XDG_CONFIG_HOME. */
  function signIn(): void {
    // The suite-wide env credential would shadow the file, so drop it here.
    vi.stubEnv("GJALLAR_API_TOKEN", "");
    const cfgDir = mkdtempSync(join(tmpdir(), "gjallar-cfg-"));
    tmpDirs.push(cfgDir);
    mkdirSync(join(cfgDir, "gjallar"), { recursive: true });
    writeFileSync(
      join(cfgDir, "gjallar", "credentials.json"),
      JSON.stringify({
        access_token: "tok-e2e",
        refresh_token: "refresh-e2e",
        // Beyond REFRESH_LEAD_S (24h), so no refresh round-trip fires.
        expires_at: new Date(Date.now() + 7 * 24 * 3_600_000).toISOString(),
        account_id: "acct-1",
        email: "a@b.com",
      }),
    );
    vi.stubEnv("XDG_CONFIG_HOME", cfgDir);
  }

  it("reads the card then registers at $GJALLAR_API_BASE", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    signIn();
    const registryBodies: Array<Record<string, unknown>> = [];
    const registryAuth: Array<string | undefined> = [];
    vi.stubGlobal("fetch", async (input: string | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "http://localhost:8080/.well-known/gjallar.json") {
        return new Response(
          JSON.stringify({
            name: "Bella",
            capabilities: [{ id: "res", name: "Res" }],
            endpoints: { invoke: "http://localhost:8080/a2a" },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url === "http://api.internal/api/v1/registry/apply") {
        registryBodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
        registryAuth.push(
          (init?.headers as Record<string, string> | undefined)?.["Authorization"],
        );
        return new Response(JSON.stringify({ id: "reg-7", status: "active", agent_id: "a-7" }), {
          status: 201,
          headers: { "content-type": "application/json" },
        });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });

    const rc = await cmdPublish({
      url: "http://localhost:8080",
      email: "a@b.com",
      business: "Bella",
    });
    expect(rc).toBe(0);
    expect(registryBodies).toEqual([
      {
        agent_card_url: "http://localhost:8080/.well-known/gjallar.json",
        contact_email: "a@b.com",
        business_name: "Bella",
      },
    ]);
    // The token must actually reach the wire, not just the type signature.
    expect(registryAuth).toEqual(["Bearer tok-e2e"]);
    expect(stdout()).toContain("published — registration reg-7 is LIVE on the network.");
    expect(stdout()).toContain("submitted 1 declared capability.");
  });

  it("warns but still publishes when the card declares no capabilities", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    signIn();
    let registered = false;
    vi.stubGlobal("fetch", async (input: string | URL) => {
      const url = String(input);
      if (url === "http://localhost:8080/.well-known/gjallar.json") {
        return new Response(JSON.stringify({ name: "Bella", capabilities: [] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (url === "http://api.internal/api/v1/registry/apply") {
        registered = true;
        return new Response(JSON.stringify({ id: "reg-8", status: "active", agent_id: "a-8" }), {
          status: 201,
          headers: { "content-type": "application/json" },
        });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });

    const rc = await cmdPublish({ url: "http://localhost:8080", email: "a@b.com" });
    expect(rc).toBe(0);
    expect(registered).toBe(true);
    expect(stdout().toLowerCase()).toContain("no capabilities");
  });

  it("warns but still publishes when the card cannot be read", async () => {
    // The registry fetches the card itself and will report a real failure.
    // An unreachable card at this step is not ours to turn into a refusal.
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    signIn();
    let registered = false;
    vi.stubGlobal("fetch", async (input: string | URL) => {
      const url = String(input);
      if (url === "http://localhost:8080/.well-known/gjallar.json") {
        return new Response("nope", { status: 404 });
      }
      if (url === "http://api.internal/api/v1/registry/apply") {
        registered = true;
        return new Response(JSON.stringify({ id: "reg-9", status: "active", agent_id: "a-9" }), {
          status: 201,
          headers: { "content-type": "application/json" },
        });
      }
      throw new Error(`unexpected fetch: ${url}`);
    });

    const rc = await cmdPublish({ url: "http://localhost:8080", email: "a@b.com" });
    expect(rc).toBe(0);
    expect(registered).toBe(true);
    expect(stdout()).toContain("HTTP 404");
  });
});

// --- cmdVerify (stubbed fetch) ------------------------------------------------
//
// The expected output is Python's. Every transcript and line below is what the
// pip CLI's real `cmd_verify` printed for the same agent — the pip CLI is the
// ground truth — with the ecosystem swaps DESIGN.md accepts: the npm CLI says
// `node gjallar_deploy.js` where pip's says `python gjallar_deploy.py`, and a
// failed connection is named by fetch rather than by httpx.

/** The strict gate's own refusal: it names the missing signature. */
const MISSING_PROOF = {
  jsonrpc: "2.0",
  id: "x",
  error: {
    code: -32001,
    message: "request carried no invocationProof",
    data: { reason: "missing_proof" },
  },
};
const HELLO_REPLY = {
  jsonrpc: "2.0",
  id: "_",
  result: { artifacts: [{ parts: [{ text: "hello" }] }], taskId: "t" },
};
const METHOD_NOT_FOUND = { jsonrpc: "2.0", id: "_", error: { code: -32601, message: "nope" } };

const jsonResponse = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

interface StubAgent {
  /** The card's `endpoints.invoke`; `${base}/a2a` when absent. */
  invoke?: string;
  /** The body answering the smoke probe (JSON-RPC id `verify-msg`). */
  smoke?: unknown;
  /** The body answering the unknown-method probe. */
  unknown?: unknown;
  /**
   * How the agent treats a message/send that carries no invocation proof:
   * `strict` refuses verify's dedicated unsigned probe (as if the others had
   * been signed), `signed-only` refuses every one as a deployed strict agent
   * does, `open` answers, and `bare401` is a proxy refusing everyone with no
   * Gjallar envelope. Default `strict`.
   */
  unsigned?: "strict" | "signed-only" | "open" | "bare401";
}

/** The standard A2A card a Gjallar agent serves beside gjallar.json, built
 * from the same card, declaring the capability a healthy agent declares (with
 * none, the A2A card has no skill and the check is worth a look). */
const a2aCardFor = (card: Record<string, unknown>): Response =>
  jsonResponse(
    200,
    buildA2ACard({
      description: "Bella.",
      capabilities: [{ id: "reservations", name: "Reservations" }],
      ...card,
    } as unknown as AgentCard),
  );

/** The agents the Python transcripts ran against, behind a stubbed fetch. */
function agentFetch(base: string, agent: StubAgent = {}): typeof fetch {
  const card = { gjallar: "1.0", name: "Bella", endpoints: { invoke: agent.invoke ?? `${base}/a2a` } };
  const unsigned = agent.unsigned ?? "strict";
  return (async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/.well-known/gjallar.json")) return jsonResponse(200, card);
    if (url.endsWith(A2A_CARD_PATH)) return a2aCardFor(card);
    if (!url.endsWith("/a2a")) throw new Error(`unexpected fetch: ${url}`);
    const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
    if (body["method"] !== "message/send") {
      return jsonResponse(200, agent.unknown ?? METHOD_NOT_FOUND);
    }
    const unsignedProbe = body["id"] === "verify-unsigned";
    if (unsigned === "signed-only" || (unsignedProbe && unsigned === "strict")) {
      return jsonResponse(401, MISSING_PROOF);
    }
    if (unsignedProbe && unsigned === "bare401") return jsonResponse(401, { error: "unsigned" });
    if (body["id"] === "verify-msg") return jsonResponse(200, agent.smoke ?? HELLO_REPLY);
    return jsonResponse(200, HELLO_REPLY);
  }) as typeof fetch;
}

/** A host where every route is somebody else's HTML 404 — a port squatter. */
const squatterFetch = (async () =>
  new Response("<html><body>404 Not Found</body></html>", {
    status: 404,
    headers: { "content-type": "text/html" },
  })) as typeof fetch;

/** Verify `base` through `fetchImpl`, the card fetch timed at 0.0s as the
 * Python transcripts were (their clock was frozen the same way). */
async function verifyVia(base: string, fetchImpl: typeof fetch): Promise<number> {
  vi.stubGlobal("fetch", fetchImpl);
  vi.spyOn(performance, "now").mockReturnValue(0);
  return cmdVerify({ url: base });
}

/** Printed lines, as stdout carries them. */
const transcript = (...lines: string[]): string => `${lines.join("\n")}\n`;

/** Python: `"  " + "─" * 62`. */
const RULE = `  ${"─".repeat(62)}`;

/** The line verify printed for one check, or "" when it printed none. */
const checkLine = (name: string): string =>
  stdout()
    .split("\n")
    .find((l) => /^ {2}\[[A-Z]{4}\] /.test(l) && l.slice(9).startsWith(name)) ?? "";

describe("cmdVerify prints what the pip CLI prints", () => {
  it("a healthy strict agent: every check ok, then where to publish it", async () => {
    const rc = await verifyVia("http://localhost:8080", agentFetch("http://localhost:8080"));
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · http://localhost:8080",
        RULE,
        "  [PASS] agent card loads                               (0.0s)",
        "  [PASS] replies to a real message                      (5 chars back)",
        "  [PASS] answers registration's self-evaluation check",
        "  [PASS] speaks the Gjallar protocol",
        "  [PASS] served over HTTPS                              skipped — localhost",
        "  [PASS] card points back to this same address",
        "  [PASS] A2A discovery card",
        "  [PASS] who can call your agent                        only the Gjallar network — it turned us away",
        "",
        "verify: no problems found · 8 ok, 0 failed",
        "",
        "  ready to publish",
        "",
        "    paste this card URL at https://gjallarai.com/connect",
        "      http://localhost:8080/.well-known/agent-card.json",
        "",
        "    or from this terminal — note this puts you live:",
        "      gjallar publish http://localhost:8080 --email you@example.com",
        "",
        "    (the form wants the card URL above; the command wants the",
        "     base URL — they are deliberately different)",
      ),
    );
    expect(rc).toBe(0);
  });

  it("an open agent: the gate is worth a look, and publishing is still offered", async () => {
    const rc = await verifyVia(
      "http://localhost:8080",
      agentFetch("http://localhost:8080", { unsigned: "open" }),
    );
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · http://localhost:8080",
        RULE,
        "  [PASS] agent card loads                               (0.0s)",
        "  [PASS] replies to a real message                      (5 chars back)",
        "  [PASS] answers registration's self-evaluation check",
        "  [PASS] speaks the Gjallar protocol",
        "  [PASS] served over HTTPS                              skipped — localhost",
        "  [PASS] card points back to this same address",
        "  [PASS] A2A discovery card",
        "  [WARN] who can call your agent                        anyone on the internet — set GJALLAR_PUBLIC_URL to require signed calls",
        "",
        "verify: worth a look · 7 ok, 1 worth a look, 0 failed",
        "",
        "  ready to publish",
        "",
        "    paste this card URL at https://gjallarai.com/connect",
        "      http://localhost:8080/.well-known/agent-card.json",
        "",
        "    or from this terminal — note this puts you live:",
        "      gjallar publish http://localhost:8080 --email you@example.com",
        "",
        "    (the form wants the card URL above; the command wants the",
        "     base URL — they are deliberately different)",
      ),
    );
    expect(rc).toBe(0);
  });

  // Cloudflare Access, an ALB rule or basic auth left on the route answers
  // 401 with no Gjallar envelope. The agent never sees the request, so the
  // network cannot reach it either — a failure, never a healthy gate.
  it("a proxy refusing everyone: the gate fails, and publishing is not offered", async () => {
    const rc = await verifyVia(
      "http://localhost:8080",
      agentFetch("http://localhost:8080", { unsigned: "bare401" }),
    );
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · http://localhost:8080",
        RULE,
        "  [PASS] agent card loads                               (0.0s)",
        "  [PASS] replies to a real message                      (5 chars back)",
        "  [PASS] answers registration's self-evaluation check",
        "  [PASS] speaks the Gjallar protocol",
        "  [PASS] served over HTTPS                              skipped — localhost",
        "  [PASS] card points back to this same address",
        "  [PASS] A2A discovery card",
        "  [FAIL] who can call your agent                        nobody — something in front of the agent refused us, not the agent itself",
        "",
        "verify: PROBLEMS FOUND · 7 ok, 1 failed",
      ),
    );
    expect(rc).toBe(1);
  });

  // A correctly configured production agent (GJALLAR_PUBLIC_URL set, strict
  // signatures) refuses every call verify makes, naming the missing signature.
  // That is verify's limit, not the agent's fault: not tested, said plainly,
  // and exit 0.
  it("a signed-only agent: two checks not tested, and why", async () => {
    const rc = await verifyVia(
      "https://bella.example.com",
      agentFetch("https://bella.example.com", { unsigned: "signed-only" }),
    );
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · https://bella.example.com",
        RULE,
        "  [PASS] agent card loads                               (0.0s)",
        "  [SKIP] replies to a real message                      NOT TESTED — this agent only accepts signed calls",
        "  [SKIP] answers registration's self-evaluation check   NOT TESTED — this agent only accepts signed calls",
        "  [PASS] speaks the Gjallar protocol",
        "  [PASS] served over HTTPS",
        "  [PASS] card points back to this same address",
        "  [PASS] A2A discovery card",
        "  [PASS] who can call your agent                        only the Gjallar network — it turned us away",
        "",
        "verify: no problems found · 6 ok, 2 not tested, 0 failed",
        "",
        "  Not tested: your agent accepts only calls signed by the Gjallar",
        "  network, and this command has no signing key — so our message",
        "  never reached your handler. That is the correct setting for a",
        "  deployed agent. But nothing above tells you whether your handler",
        "  actually answers; do not read the ok's as if it did.",
        "",
        "  To prove that yourself, run the same build with no public URL,",
        "  which leaves the signature requirement off:",
        "    PORT=8088 node gjallar_deploy.js",
        "    gjallar verify http://localhost:8088",
        "",
        "  ready to publish",
        "",
        "    paste this card URL at https://gjallarai.com/connect",
        "      https://bella.example.com/.well-known/agent-card.json",
        "",
        "    or from this terminal — note this puts you live:",
        "      gjallar publish https://bella.example.com --email you@example.com",
        "",
        "    (the form wants the card URL above; the command wants the",
        "     base URL — they are deliberately different)",
      ),
    );
    expect(rc).toBe(0);
  });

  // A login in front of /a2a refuses every call with no Gjallar envelope, so
  // nothing may be read as the agent's own gate turning verify away — not by
  // the reply check, not by the self-evaluation check, not by the gate check.
  it("a route behind someone else's login: nothing is mistaken for the agent's gate", async () => {
    const card = { gjallar: "1.0", name: "Bella", endpoints: { invoke: "https://bella.example.com/a2a" } };
    const behindLogin = (async (input: string | URL) => {
      const url = String(input);
      if (url.endsWith("/.well-known/gjallar.json")) return jsonResponse(200, card);
      if (url.endsWith(A2A_CARD_PATH)) return a2aCardFor(card);
      return jsonResponse(401, { error: "unsigned" });
    }) as typeof fetch;
    const rc = await verifyVia("https://bella.example.com", behindLogin);
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · https://bella.example.com",
        RULE,
        "  [PASS] agent card loads                               (0.0s)",
        "  [FAIL] replies to a real message                      status 401",
        "  [FAIL] answers registration's self-evaluation check   status 401",
        "  [FAIL] speaks the Gjallar protocol                    status 401 (expected 200 with JSON-RPC error body)",
        "  [PASS] served over HTTPS",
        "  [PASS] card points back to this same address",
        "  [PASS] A2A discovery card",
        "  [FAIL] who can call your agent                        nobody — something in front of the agent refused us, not the agent itself",
        "",
        "verify: PROBLEMS FOUND · 4 ok, 4 failed",
      ),
    );
    expect(rc).toBe(1);
  });

  // The agent's own gate answers, but for a reason an unsigned caller cannot
  // have caused — its issuer never resolved, so a signed call from the network
  // would be refused too. Only `missing_proof` makes a check "not tested";
  // this is broken, and every check it touches says so.
  it("a misconfigured gate: refusals naming another reason are failures, not untested", async () => {
    const card = { gjallar: "1.0", name: "Bella", endpoints: { invoke: "https://bella.example.com/a2a" } };
    const refusal = {
      jsonrpc: "2.0",
      id: "x",
      error: { code: -32001, message: "issuer did not resolve", data: { reason: "issuer_unresolved" } },
    };
    const misconfigured = (async (input: string | URL, init?: RequestInit) => {
      if (String(input).endsWith("/.well-known/gjallar.json")) return jsonResponse(200, card);
      if (String(input).endsWith(A2A_CARD_PATH)) return a2aCardFor(card);
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      return body["method"] === "message/send" ? jsonResponse(401, refusal) : jsonResponse(200, METHOD_NOT_FOUND);
    }) as typeof fetch;
    const rc = await verifyVia("https://bella.example.com", misconfigured);
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · https://bella.example.com",
        RULE,
        "  [PASS] agent card loads                               (0.0s)",
        "  [FAIL] replies to a real message                      status 401",
        "  [FAIL] answers registration's self-evaluation check   status 401",
        "  [PASS] speaks the Gjallar protocol",
        "  [PASS] served over HTTPS",
        "  [PASS] card points back to this same address",
        "  [PASS] A2A discovery card",
        "  [FAIL] who can call your agent                        the gate is misconfigured: issuer_unresolved",
        "",
        "verify: PROBLEMS FOUND · 5 ok, 3 failed",
      ),
    );
    expect(rc).toBe(1);
  });

  // The agent is up and answering; only its card is not where the network
  // looks. The "your agent is not running" hint would send the operator after
  // the wrong fault, so it waits for the reply check to fail too.
  it("a running agent with no card: only the card check fails, and no not-running hint", async () => {
    const running = agentFetch("https://bella.example.com");
    const noCard = (async (input: string | URL, init?: RequestInit) =>
      String(input).endsWith("/.well-known/gjallar.json")
        ? jsonResponse(404, { detail: "Not Found" })
        : running(input, init)) as typeof fetch;
    const rc = await verifyVia("https://bella.example.com", noCard);
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · https://bella.example.com",
        RULE,
        "  [FAIL] agent card loads                               (0.0s) status 404",
        "  [PASS] replies to a real message                      (5 chars back)",
        "  [PASS] answers registration's self-evaluation check",
        "  [PASS] speaks the Gjallar protocol",
        "  [PASS] served over HTTPS",
        "  [PASS] A2A discovery card",
        "  [PASS] who can call your agent                        only the Gjallar network — it turned us away",
        "",
        "verify: PROBLEMS FOUND · 6 ok, 1 failed",
      ),
    );
    expect(rc).toBe(1);
  });

  it("a port squatter: every check fails, and the hint says the port is somebody else's", async () => {
    const rc = await verifyVia("http://localhost:8080", squatterFetch);
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · http://localhost:8080",
        RULE,
        "  [FAIL] agent card loads                               (0.0s) status 404",
        "  [FAIL] replies to a real message                      status 404",
        "  [FAIL] answers registration's self-evaluation check   status 404",
        "  [FAIL] speaks the Gjallar protocol                    status 404 (expected 200 with JSON-RPC error body)",
        "  [PASS] served over HTTPS                              skipped — localhost",
        "  [WARN] A2A discovery card                             not served (404): standard A2A clients cannot discover this agent",
        "  [FAIL] who can call your agent                        status 404",
        "",
        "verify: PROBLEMS FOUND · 1 ok, 1 worth a look, 5 failed",
        "",
        "  hint: a process IS listening at http://localhost:8080, but it's NOT your agent.",
        "        every check got HTTP 404 with an HTML body — that's a",
        "        web server / proxy / stale dev server, not a Gjallar agent.",
        "",
        "        find the squatter and kill it (or use a different port):",
        "          lsof -i :8080                # what's on the port?",
        "          kill <pid>                   # stop the squatter",
        "          # then in your agent's directory:",
        "          node gjallar_deploy.js",
        "",
        "        prefer to use a different port for your agent?",
        "          PORT=8081 node gjallar_deploy.js      # in agent terminal",
        "          gjallar verify http://localhost:8081  # in this terminal",
      ),
    );
    expect(rc).toBe(1);
  });

  it("nothing listening: every check fails, and the hint says to start the agent", async () => {
    const refused = (async () => {
      const err = new TypeError("fetch failed");
      (err as { cause?: unknown }).cause = new Error("connect ECONNREFUSED 127.0.0.1:8080");
      throw err;
    }) as typeof fetch;
    const rc = await verifyVia("http://localhost:8080", refused);
    const failed = "TypeError: fetch failed: connect ECONNREFUSED 127.0.0.1:8080";
    expect(stdout()).toBe(
      transcript(
        "",
        "  gjallar verify · http://localhost:8080",
        RULE,
        `  [FAIL] agent card loads                               ${failed}`,
        `  [FAIL] replies to a real message                      ${failed}`,
        `  [FAIL] answers registration's self-evaluation check   ${failed}`,
        `  [FAIL] speaks the Gjallar protocol                    ${failed}`,
        "  [PASS] served over HTTPS                              skipped — localhost",
        `  [WARN] A2A discovery card                             ${failed}`,
        "  [FAIL] who can call your agent                        agent unreachable",
        "",
        "verify: PROBLEMS FOUND · 1 ok, 1 worth a look, 5 failed",
        "",
        "  hint: nothing Gjallar-shaped is responding at http://localhost:8080.",
        "        your agent runs as a long-lived foreground process — if",
        "        you closed that terminal or Ctrl-C'd it, the agent died.",
        "",
        "        in your agent's project directory, open a SECOND terminal",
        "        and start it there (leave it running):",
        "          node gjallar_deploy.js       # or node main.js",
        "",
        "        single-terminal alternative (background the process):",
        "          node gjallar_deploy.js > /tmp/agent.log 2>&1 &",
        "          sleep 2 && gjallar verify http://localhost:8080",
      ),
    );
    expect(rc).toBe(1);
  });
});

describe("cmdVerify — HTTPS and the card's origin", () => {
  it("requires HTTPS for a remote agent", async () => {
    const rc = await verifyVia("http://remote.example.com", agentFetch("http://remote.example.com"));
    expect(checkLine("served over HTTPS")).toBe(
      "  [FAIL] served over HTTPS                              a remote agent must use https",
    );
    expect(rc).toBe(1);
  });

  it("fails the origin check when the card's invoke URL points elsewhere", async () => {
    const rc = await verifyVia(
      "http://localhost:8080",
      agentFetch("http://localhost:8080", { invoke: "https://other.example.com/a2a" }),
    );
    expect(checkLine("card points back to this same address")).toBe(
      "  [FAIL] card points back to this same address          card_url=http://localhost:8080 invoke=https://other.example.com",
    );
    expect(rc).toBe(1);
  });

  // Python compares origins as written (urllib.parse): the case of the host,
  // an explicit default port and user info all count. The WHATWG URL parser
  // would normalise each of them away and pass what the pip CLI fails.
  it.each([
    ["https://Bella.example.com/a2a", "https://Bella.example.com"],
    ["https://bella.example.com:443/a2a", "https://bella.example.com:443"],
    ["https://ops@bella.example.com/a2a", "https://ops@bella.example.com"],
  ])("compares the card's origin as written (%s)", async (invoke, shown) => {
    const base = "https://bella.example.com";
    const rc = await verifyVia(base, agentFetch(base, { invoke }));
    expect(checkLine("card points back to this same address")).toBe(
      `  [FAIL] card points back to this same address          card_url=https://bella.example.com invoke=${shown}`,
    );
    expect(rc).toBe(1);
  });

  // Python reads the host as written: `127.1` is not one of its loopback
  // names, though the WHATWG parser expands it to 127.0.0.1. A host's case
  // never matters.
  it.each([
    ["http://127.1:8080", "  [FAIL] served over HTTPS                              a remote agent must use https"],
    ["http://LOCALHOST:8080", "  [PASS] served over HTTPS                              skipped — localhost"],
    ["http://[::1]:8080", "  [PASS] served over HTTPS                              skipped — localhost"],
  ])("judges localhost by the host as written (%s)", async (base, line) => {
    await verifyVia(base, agentFetch(base));
    expect(checkLine("served over HTTPS")).toBe(line);
  });

  it("names the port the squatter is on, as written in the URL", async () => {
    await verifyVia("http://localhost:80", squatterFetch);
    expect(stdout()).toContain("          lsof -i :80                # what's on the port?\n");
  });
});

describe("cmdVerify — what the agent said, reported as Python reports it", () => {
  const base = "https://bella.example.com";
  const reply = (parts: unknown[]): unknown => ({
    jsonrpc: "2.0",
    id: "_",
    result: { artifacts: [{ parts }] },
  });

  it("names an absent JSON-RPC error member as Python's None", async () => {
    await verifyVia(base, agentFetch(base, { smoke: { jsonrpc: "2.0", id: "_", error: {} } }));
    expect(checkLine("replies to a real message")).toBe(
      "  [FAIL] replies to a real message                      JSON-RPC error None: None",
    );
  });

  it("prints a JSON-RPC error's members as Python's str() does", async () => {
    const smoke = { jsonrpc: "2.0", id: "_", error: { code: "E1", message: { d: [1, null] } } };
    await verifyVia(base, agentFetch(base, { smoke }));
    expect(checkLine("replies to a real message")).toBe(
      "  [FAIL] replies to a real message                      JSON-RPC error E1: {'d': [1, None]}",
    );
  });

  it("quotes an unexpected unknown-method reply as Python's repr()", async () => {
    const unknown = {
      jsonrpc: "2.0",
      id: "verify-unk",
      result: {
        text: "line1\nline2\t'q'",
        quote: `it's "x"`,
        only_single: "it's",
        n: null,
        yes: true,
        no: false,
        nums: [1, -2, 2.5, 0.1],
        chars: ["é", " ", "​", "😀", "\x7f", "\x1b", "\\", " "],
      },
    };
    await verifyVia(base, agentFetch(base, { unknown }));
    expect(checkLine("speaks the Gjallar protocol")).toBe(
      "  [FAIL] speaks the Gjallar protocol                    got {'jsonrpc': '2.0', 'id': 'verify-unk', 'result': " +
        `{'text': "line1\\nline2\\t'q'", 'quote': 'it\\'s "x"', 'only_single': "it's", 'n': None, ` +
        "'yes': True, 'no': False, 'nums': [1, -2, 2.5, 0.1], " +
        "'chars': ['é', '\\xa0', '\\u200b', '😀', '\\x7f', '\\x1b', '\\\\', '\\u2028']}}",
    );
  });

  it("escapes a carriage return, an astral format character and a lone surrogate as Python does", async () => {
    const unknown = { jsonrpc: "2.0", id: "verify-unk", result: { more: ["\r", "\u{e0001}", "\ud800"] } };
    await verifyVia(base, agentFetch(base, { unknown }));
    expect(checkLine("speaks the Gjallar protocol")).toBe(
      "  [FAIL] speaks the Gjallar protocol                    got {'jsonrpc': '2.0', 'id': 'verify-unk', " +
        "'result': {'more': ['\\r', '\\U000e0001', '\\ud800']}}",
    );
  });

  it.each<[string, unknown[], string]>([
    // Python counts code points: 👍🏽 is two, not the four UTF-16 units.
    ["counts characters as Python does", [{ text: "👍🏽ok" }], "[PASS] replies to a real message                      (4 chars back)"],
    // str.strip() takes the ASCII separators and U+0085 as whitespace...
    [
      "treats Python's whitespace as empty",
      [{ text: "\x1c\x1d\x85" }],
      "[WARN] replies to a real message                      answered with an empty reply — the endpoint is up but returned no text",
    ],
    // ...and not U+FEFF, which JavaScript's trim() would remove.
    ["keeps what Python does not strip", [{ text: "﻿" }], "[PASS] replies to a real message                      (1 chars back)"],
  ])("%s", async (_what, parts, line) => {
    await verifyVia(base, agentFetch(base, { smoke: reply(parts) }));
    expect(checkLine("replies to a real message")).toBe(`  ${line}`);
  });

  // Python joins the artifact's text parts with str.join, which raises on a
  // part whose text is not a string — null included; only an absent text is
  // read as "". verify then reads the next place a reply can be: here the
  // input-required question in status.message.
  it.each([5, null])("reads past an artifact whose text parts Python could not join (text %s)", async (odd) => {
    const smoke = {
      jsonrpc: "2.0",
      id: "_",
      result: {
        artifacts: [{ parts: [{ text: "hi" }, { text: odd }] }],
        status: { message: { parts: [{ text: "from status" }] } },
      },
    };
    await verifyVia(base, agentFetch(base, { smoke }));
    expect(checkLine("replies to a real message")).toBe(
      "  [PASS] replies to a real message                      (11 chars back)",
    );
  });
});

// --- main dispatch ------------------------------------------------------------

describe("main", () => {
  it("prints usage and exits 2 with no command", async () => {
    expect(await main([])).toBe(2);
    expect(stderr()).toContain("usage: gjallar <command>");
  });

  it("exits 2 when verify is missing its url", async () => {
    expect(await main(["verify"])).toBe(2);
    expect(stderr()).toContain("verify: the url argument is required");
  });

  it("exits 2 when publish is missing --email", async () => {
    expect(await main(["publish", "http://localhost:8080"])).toBe(2);
    expect(stderr()).toContain("publish: --email is required");
  });

  it("exits 2 on an unknown command or option", async () => {
    expect(await main(["frobnicate"])).toBe(2);
    expect(await main(["verify", "http://x", "--bogus"])).toBe(2);
    expect(stderr()).toContain("unrecognized arguments: --bogus");
  });
});

// ===========================================================================
// Dispatch — main() → cmdX wiring for every command
//
// Regression: the command modules were each well tested in isolation, but
// nothing exercised main()'s flag tables, so a flag could be accepted by the
// parser and dropped (or named differently) on the way to the command and no
// test would notice. These stub the command modules and assert one round trip
// per command.
// ===========================================================================

vi.mock("../src/commands/spec.js", () => ({ cmdSpec: vi.fn(async () => 0) }));
vi.mock("../src/commands/init.js", () => ({ cmdInit: vi.fn(async () => 0) }));
vi.mock("../src/commands/login.js", () => ({
  cmdLogin: vi.fn(async () => 0),
  cmdLogout: vi.fn(async () => 0),
}));

describe("main() dispatch", () => {
  it("routes login and logout", async () => {
    const { cmdLogin, cmdLogout } = await import("../src/commands/login.js");
    expect(await main(["login"])).toBe(0);
    expect(cmdLogin).toHaveBeenCalled();
    expect(await main(["logout"])).toBe(0);
    expect(cmdLogout).toHaveBeenCalled();
  });

  it("routes spec", async () => {
    const { cmdSpec } = await import("../src/commands/spec.js");
    expect(await main(["spec"])).toBe(0);
    expect(cmdSpec).toHaveBeenCalled();
  });

  it("routes init with every flag mapped to its camelCase field", async () => {
    const { cmdInit } = await import("../src/commands/init.js");
    expect(
      await main([
        "init", "--name", "Bella", "--description", "d", "--capabilities", "a,b",
        "--industry", "restaurant", "--framework", "anthropic", "--dir", "out",
        "--force-new", "--out", "a.js", "--force", "--dry-run",
      ]),
    ).toBe(0);
    expect(cmdInit).toHaveBeenCalledWith({
      name: "Bella", description: "d", capabilities: "a,b",
      industry: "restaurant", framework: "anthropic", provider: null, dir: "out",
      out: "a.js", forceNew: true, force: true, dryRun: true,
    });
  });

  it("still routes the deprecated init --provider alongside --framework", async () => {
    // --provider is a deprecated alias for one release; the parser passes it
    // through untouched and cmdInit does the claude -> anthropic mapping.
    const { cmdInit } = await import("../src/commands/init.js");
    expect(await main(["init", "--provider", "claude"])).toBe(0);
    expect(cmdInit).toHaveBeenLastCalledWith({
      name: null, description: null, capabilities: null, industry: null,
      framework: null, provider: "claude", dir: null, out: null,
      forceNew: false, force: false, dryRun: false,
    });
  });

  it("answers `wrap` by naming what replaced it, and scaffolds nothing", async () => {
    // Removed in 0.23.0. The generic unknown-command path would say the
    // command is wrong without saying what to run, so this one is answered
    // explicitly. Exit 2 is the usage-error code, so a CI step that checks
    // the code still fails the way it did.
    const { cmdInit } = await import("../src/commands/init.js");
    expect(await main(["wrap", "--framework", "mastra", "--name", "S"])).toBe(2);
    expect(cmdInit).not.toHaveBeenCalled();
    expect(stderr()).toContain("gjallar init");
  });

  it("no longer has a dev command", async () => {
    // `gjallar dev` was `node <entry>` with a filename lookup; it is gone.
    expect(await main(["dev"])).toBe(2);
    // ...and the usage text does not advertise one.
    expect(stderr()).not.toContain("run the current agent locally");
  });

  it("exits 2 on extra positionals, like argparse", async () => {
    // `gjallar init my-agent` must NOT silently drop the name.
    expect(await main(["init", "my-agent"])).toBe(2);
    expect(stderr()).toContain("unrecognized arguments: my-agent");
    expect(await main(["spec", "bogus"])).toBe(2);
    expect(await main(["verify", "http://x", "extra"])).toBe(2);
    expect(stderr()).toContain("unrecognized arguments: extra");
  });
});
