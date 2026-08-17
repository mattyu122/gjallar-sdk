/**
 * CLI tests — mirrors the Python suite `tests/test_publish.py` (probe-gated
 * publish) and locks the `gjallar verify` check table + hints.
 */

import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Action, Probe } from "../src/capabilities.js";
import {
  cmdPublish,
  cmdVerify,
  main,
  publish,
  resolveSpecs,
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

const passingPost = (): Record<string, unknown> => ({
  result: { artifacts: [{ parts: [{ text: "ok!" }] }] },
});

const failingPost = (): Record<string, unknown> => ({
  result: { artifacts: [{ parts: [{ text: "sorry, no" }] }] },
});

function bookSpecs(): Record<string, Action> {
  return {
    book: new Action({
      id: "book",
      probe: new Probe({ exampleInput: "x", expect: Probe.contains("ok") }),
    }),
  };
}

describe("publish", () => {
  it("gates on a failing probe and never POSTs to the network", async () => {
    const posted: Array<[string, Record<string, unknown>]> = [];
    const rc = await publish({
      base: "https://bella.example.com",
      contactEmail: "a@b.com",
      businessName: "Bella",
      specs: bookSpecs(),
      probePost: failingPost,
      httpPost: (url, { json }) => {
        posted.push([url, json]);
        return new Resp();
      },
    });
    expect(rc).toBe(1); // refused: probe failed
    expect(posted).toEqual([]); // never POSTed to the network
    expect(stdout()).toContain("publish refused — 1 capability probe(s) FAILING:");
  });

  it("registers when probes pass (exact payload, GJALLAR_API_BASE honored)", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "https://api.gjallar.test");
    const posted: Array<[string, Record<string, unknown>, Record<string, string>]> = [];
    const rc = await publish({
      base: "https://bella.example.com/",
      contactEmail: "a@b.com",
      businessName: "Bella",
      specs: bookSpecs(),
      probePost: passingPost,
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

  it("refuses without a token and never reaches the network", async () => {
    // /registry/apply requires auth; an unauthenticated request would just
    // burn a round-trip to be told so.
    const posted: string[] = [];
    const rc = await publish({
      base: "https://bella.example.com",
      contactEmail: "a@b.com",
      businessName: "Bella",
      specs: bookSpecs(),
      probePost: passingPost,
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
      specs: bookSpecs(),
      probePost: passingPost,
      loadAuthHeaders: async () => ({ Authorization: "Bearer tok-123" }),
      httpPost: () => new Resp(500),
    });
    expect(rc).toBe(1);
    expect(stdout()).toContain("publish failed: HTTP 500");
  });
});

// --- resolveSpecs (--probes-from FILE#EXPORT) --------------------------------

describe("resolveSpecs", () => {
  const tmpDirs: string[] = [];
  afterEach(() => {
    for (const d of tmpDirs.splice(0)) rmSync(d, { recursive: true, force: true });
  });

  function writeAgentModule(): string {
    const dir = mkdtempSync(join(tmpdir(), "gjallar-cli-"));
    tmpDirs.push(dir);
    const modPath = join(dir, "myagent.mjs");
    writeFileSync(
      modPath,
      [
        "export const bella = { capabilitySpecs: { res: { probe: {",
        '  exampleInput: "book",',
        '  expect: { kind: "contains", check: (r) => [r.toLowerCase().includes("confirm"),',
        "    r.toLowerCase().includes(\"confirm\") ? \"matched\" : \"expected to contain 'confirm'\"] },",
        "} } } };",
        "export default bella;",
        "",
      ].join("\n"),
    );
    return modPath;
  }

  it("imports FILE#EXPORT and reads capabilitySpecs", async () => {
    const modPath = writeAgentModule();
    const specs = await resolveSpecs(`${modPath}#bella`);
    expect(Object.keys(specs)).toEqual(["res"]);
  });

  it("defaults the export name to 'agent' and accepts a default export", async () => {
    const modPath = writeAgentModule();
    const specs = await resolveSpecs(modPath); // no #export → "agent" → default
    expect(Object.keys(specs)).toEqual(["res"]);
  });

  it("throws a clear error for a missing export", async () => {
    const modPath = writeAgentModule();
    await expect(resolveSpecs(`${modPath}#nope`)).rejects.toThrow(/has no export 'nope'/);
  });
});

// --- cmdPublish end-to-end (stubbed fetch, temp agent module) ----------------

describe("cmdPublish", () => {
  const tmpDirs: string[] = [];
  afterEach(() => {
    for (const d of tmpDirs.splice(0)) rmSync(d, { recursive: true, force: true });
  });

  it("probes over /a2a then registers at $GJALLAR_API_BASE", async () => {
    const dir = mkdtempSync(join(tmpdir(), "gjallar-cli-"));
    tmpDirs.push(dir);
    const modPath = join(dir, "agentmod.mjs");
    writeFileSync(
      modPath,
      'export const agent = { capabilitySpecs: { res: { probe: { exampleInput: "book",' +
        ' expect: { kind: "contains", check: (r) => [r.includes("confirm"), "matched"] } } } } };\n',
    );

    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    // Real credentials on disk, redirected via XDG_CONFIG_HOME, so this
    // exercises the genuine `gjallar login` path rather than an injection.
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
    const registryBodies: Array<Record<string, unknown>> = [];
    const registryAuth: Array<string | undefined> = [];
    vi.stubGlobal("fetch", async (input: string | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "http://localhost:8080/a2a") {
        return new Response(
          JSON.stringify({
            jsonrpc: "2.0",
            id: "probe",
            result: { artifacts: [{ parts: [{ kind: "text", text: "confirmed" }] }] },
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
      probesFrom: `${modPath}#agent`,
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
  });

  it("refuses to publish when no verifiable capabilities are declared", async () => {
    const dir = mkdtempSync(join(tmpdir(), "gjallar-cli-"));
    tmpDirs.push(dir);
    const modPath = join(dir, "empty.mjs");
    writeFileSync(modPath, "export const agent = { capabilitySpecs: {} };\n");
    const rc = await cmdPublish({
      url: "http://localhost:8080",
      email: "a@b.com",
      probesFrom: `${modPath}#agent`,
    });
    expect(rc).toBe(1);
    expect(stdout()).toContain(
      "no verifiable capabilities declared — nothing to publish as verified.",
    );
    expect(stdout()).toContain("declare Action(id=..., probe=Probe(...))");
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
  it("passes all five checks against a healthy localhost agent", async () => {
    vi.stubGlobal("fetch", happyFetchStub("http://localhost:8080"));
    const rc = await cmdVerify({ url: "http://localhost:8080" });
    expect(rc).toBe(0);
    const out = stdout();
    expect(out).toContain("[PASS] card fetch");
    expect(out).toContain("[PASS] message/send");
    expect(out).toContain("[PASS] unknown-method returns -32601");
    expect(out).toContain("[PASS] HTTPS check skipped (localhost)");
    expect(out).toContain("[PASS] card origin matches invoke origin");
    expect(out).toContain("verify: 5 passed, 0 warned, 0 failed");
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
vi.mock("../src/commands/dev.js", () => ({ cmdDev: vi.fn(async () => 0) }));
vi.mock("../src/commands/init.js", () => ({ cmdInit: vi.fn(async () => 0) }));
vi.mock("../src/commands/wrap.js", () => ({ cmdWrap: vi.fn(async () => 0) }));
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

  it("routes dev and passes --entry", async () => {
    const { cmdDev } = await import("../src/commands/dev.js");
    expect(await main(["dev", "--entry", "server.js"])).toBe(0);
    expect(cmdDev).toHaveBeenCalledWith({ entry: "server.js" });
    expect(await main(["dev"])).toBe(0);
    expect(cmdDev).toHaveBeenLastCalledWith({ entry: null });
  });

  it("routes init with every flag mapped to its camelCase field", async () => {
    const { cmdInit } = await import("../src/commands/init.js");
    expect(
      await main([
        "init", "--name", "Bella", "--description", "d", "--capabilities", "a,b",
        "--industry", "restaurant", "--provider", "claude", "--dir", "out",
        "--force-new",
      ]),
    ).toBe(0);
    expect(cmdInit).toHaveBeenCalledWith({
      name: "Bella", description: "d", capabilities: "a,b",
      industry: "restaurant", provider: "claude", dir: "out", forceNew: true,
    });
  });

  it("routes wrap with every documented flag", async () => {
    const { cmdWrap } = await import("../src/commands/wrap.js");
    expect(
      await main([
        "wrap", "--framework", "mastra", "--name", "S", "--description", "d",
        "--capabilities", "support", "--industry", "saas", "--out", "a.js",
        "--dry-run", "--yes", "--force",
      ]),
    ).toBe(0);
    expect(cmdWrap).toHaveBeenCalledWith({
      framework: "mastra", name: "S", description: "d", capabilities: "support",
      industry: "saas", out: "a.js", force: true, dryRun: true, yes: true,
    });
  });

  it("rejects wrap --dir (Python has no such flag; it collides with init --dir)", async () => {
    expect(await main(["wrap", "--dir", "elsewhere"])).toBe(2);
    expect(stderr()).toContain("unrecognized argument: --dir");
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
