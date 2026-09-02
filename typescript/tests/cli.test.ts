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
    this.body = body ?? { registration_id: "reg-1", status: "pending" };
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
      base: "https://bella.example.com/",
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
      agent_card_url: "https://bella.example.com/.well-known/gjallar.json",
      contact_email: "a@b.com",
      business_name: "Bella",
    });
    expect(stdout()).toContain("published — registration reg-1 (pending).");
  });

  it("proceeds when no capabilities are declared", async () => {
    // The 0.20.0 behaviour change. The agent is undiscoverable and we say so,
    // but whether to publish anyway is the operator's call.
    vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
    const posted: string[] = [];
    const rc = await publish({
      base: "https://bella.example.com",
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
      base: "https://bella.example.com",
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
      base: "https://bella.example.com",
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
      base: "https://bella.example.com",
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
      base: "https://bella.example.com",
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
      base: "https://bella.example.com",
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
        return new Response(JSON.stringify({ id: "reg-7", status: "pending" }), {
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
    expect(stdout()).toContain("published — registration reg-7 (pending).");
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
        return new Response(JSON.stringify({ id: "reg-8", status: "pending" }), {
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
        return new Response(JSON.stringify({ id: "reg-9", status: "pending" }), {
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

function happyFetchStub(baseOrigin: string): typeof fetch {
  const card = {
    gjallar: "1.0",
    name: "Bella",
    endpoints: { invoke: `${baseOrigin}/a2a` },
  };
  return (async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/.well-known/gjallar.json")) {
      return new Response(JSON.stringify(card), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    if (url.endsWith("/a2a")) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      // A strict signature gate rejects the one deliberately unsigned probe.
      // The open-gate (WARN) and odd-status (FAIL) branches live in
      // verify.test.ts; here the agent is simply healthy.
      if (body["id"] === "verify-unsigned") {
        return new Response(JSON.stringify({ error: "unsigned" }), {
          status: 401,
          headers: { "content-type": "application/json" },
        });
      }
      if (body["method"] === "message/send") {
        return new Response(
          JSON.stringify({
            jsonrpc: "2.0",
            id: body["id"],
            result: { artifacts: [{ parts: [{ kind: "text", text: "hello" }] }], taskId: "t" },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          jsonrpc: "2.0",
          id: body["id"],
          error: { code: -32601, message: "Method not found" },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    throw new Error(`unexpected fetch: ${url}`);
  }) as typeof fetch;
}

describe("cmdVerify", () => {
  it("passes every check against a healthy, strict localhost agent", async () => {
    vi.stubGlobal("fetch", happyFetchStub("http://localhost:8080"));
    const rc = await cmdVerify({ url: "http://localhost:8080" });
    expect(rc).toBe(0);
    const out = stdout();
    expect(out).toContain("[PASS] card fetch");
    expect(out).toContain("[PASS] message/send");
    expect(out).toContain("[PASS] unknown-method returns -32601");
    expect(out).toContain("[PASS] HTTPS check skipped (localhost)");
    expect(out).toContain("[PASS] card origin matches invoke origin");
    expect(out).toContain("[PASS] signature gate");
    expect(out).toContain("verify: 6 passed, 0 warned, 0 failed");
  });

  it("requires HTTPS for remote agents", async () => {
    vi.stubGlobal("fetch", happyFetchStub("http://remote.example.com"));
    const rc = await cmdVerify({ url: "http://remote.example.com" });
    expect(rc).toBe(1);
    expect(stdout()).toContain("[FAIL] HTTPS required for remote agents");
  });

  it("hints 'nothing responding' when every probe fails to connect", async () => {
    vi.stubGlobal("fetch", (async () => {
      const err = new TypeError("fetch failed");
      (err as { cause?: unknown }).cause = new Error("connect ECONNREFUSED 127.0.0.1:8080");
      throw err;
    }) as typeof fetch);
    const rc = await cmdVerify({ url: "http://localhost:8080" });
    expect(rc).toBe(1);
    const out = stdout();
    expect(out).toContain("[FAIL] card fetch TypeError: fetch failed: connect ECONNREFUSED");
    expect(out).toContain("hint: nothing Gjallar-shaped is responding at http://localhost:8080");
  });

  it("hints 'NOT your agent' when every probe gets an HTML 404 (port squatter)", async () => {
    vi.stubGlobal("fetch", (async () =>
      new Response("<html><body>404 Not Found</body></html>", {
        status: 404,
        headers: { "content-type": "text/html" },
      })) as typeof fetch);
    const rc = await cmdVerify({ url: "http://localhost:8080" });
    expect(rc).toBe(1);
    const out = stdout();
    expect(out).toContain("hint: a process IS listening at http://localhost:8080, but it's NOT your agent.");
    expect(out).toContain("lsof -i :8080");
  });

  it("fails the origin check when the card's invoke URL points elsewhere", async () => {
    vi.stubGlobal("fetch", happyFetchStub("https://other.example.com"));
    const rc = await cmdVerify({ url: "http://localhost:8080" });
    expect(rc).toBe(1);
    expect(stdout()).toContain(
      "[FAIL] card origin matches invoke origin card_url=http://localhost:8080 invoke=https://other.example.com",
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
    expect(stderr()).toContain("unrecognized argument: --bogus");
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

  it("routes wrap to the same scaffolder as init", async () => {
    // `wrap` is a hidden alias, not a second command: same parser, same
    // handler. It stays so the guides and scripts that say `gjallar wrap`
    // keep working after the merge.
    const { cmdInit } = await import("../src/commands/init.js");
    expect(
      await main([
        "wrap", "--framework", "mastra", "--name", "S", "--out", "a.js",
        "--dry-run", "--force",
      ]),
    ).toBe(0);
    expect(cmdInit).toHaveBeenLastCalledWith({
      name: "S", description: null, capabilities: null, industry: null,
      framework: "mastra", provider: null, dir: null, out: "a.js",
      forceNew: false, force: true, dryRun: true,
    });
  });

  it("accepts --dir on wrap too, because it is the same command", async () => {
    // Before the merge `wrap --dir` was a usage error. One flag set now.
    const { cmdInit } = await import("../src/commands/init.js");
    expect(await main(["wrap", "--dir", "elsewhere"])).toBe(0);
    expect(cmdInit).toHaveBeenLastCalledWith(
      expect.objectContaining({ dir: "elsewhere" }),
    );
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
