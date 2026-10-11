/**
 * Tests for the simple `serve()` / `buildAgent()` / `defineAgent()` API.
 * Mirrors the server-relevant parts of ../tests/test_simple.py.
 */

import { once } from "node:events";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GjallarAgent } from "../src/agent.js";
import { Action } from "../src/capabilities.js";
import { HarnessConfig } from "../src/harness/config.js";
import { logger, setGjallarLogLevel } from "../src/logger.js";
import {
  DEFINE_AGENT_OPTION_KEYS,
  PUBLIC_URL_ENV,
  buildAgent,
  defineAgent,
  resolvePort,
  serve,
} from "../src/simple.js";
import type { DefineAgentOptions } from "../src/simple.js";

const syncHandler = (message: string): string => `sync: ${message}`;
const asyncHandler = async (message: string): Promise<string> => `async: ${message}`;
const asyncWithSession = async (message: string, ctx: { id: string }): Promise<string> =>
  `async+ctx[${ctx.contextId}]: ${message}`;

async function withServer(
  agent: GjallarAgent,
  fn: (baseUrl: string) => Promise<void>,
): Promise<void> {
  const app = await agent.createApp();
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    await fn(`http://127.0.0.1:${port}`);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

async function postA2a(baseUrl: string, text: string): Promise<Record<string, any>> {
  const resp = await fetch(`${baseUrl}/a2a`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      jsonrpc: "2.0",
      method: "message/send",
      params: { message: { role: "ROLE_USER", parts: [{ kind: "text", text }] } },
      id: "req-1",
    }),
  });
  expect(resp.status).toBe(200);
  return (await resp.json()) as Record<string, any>;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

describe("buildAgent — shape, defaults, cap normalization", () => {
  it("returns a GjallarAgent instance with a stable id", () => {
    const agent = buildAgent({
      name: "Test",
      description: "A test agent",
      capabilities: ["menu_catalog"],
      handler: syncHandler,
    });
    expect(agent).toBeInstanceOf(GjallarAgent);
    expect(agent.name).toBe("Test");
    expect(agent.agentId).toBeTruthy();
  });

  it("normalizes string capabilities", () => {
    const agent = buildAgent({
      name: "Test",
      capabilities: ["reservations", "menu_catalog"],
      handler: syncHandler,
    });
    expect(agent.capabilities).toEqual([
      { id: "reservations", name: "Reservations" },
      { id: "menu_catalog", name: "Menu Catalog" },
    ]);
  });

  it("accepts dict capabilities", () => {
    const agent = buildAgent({
      name: "Test",
      capabilities: [{ id: "x", name: "X", description: "thing" }],
      handler: syncHandler,
    });
    expect(agent.capabilities[0]!["id"]).toBe("x");
  });

  it("rejects an invalid capability type", () => {
    expect(() =>
      buildAgent({
        name: "Test",
        capabilities: [42 as never],
        handler: syncHandler,
      }),
    ).toThrow(TypeError);
  });

  it("rejects a capability dict without id", () => {
    expect(() =>
      buildAgent({
        name: "Test",
        capabilities: [{ name: "No ID" }],
        handler: syncHandler,
      }),
    ).toThrow(/missing 'id'/);
  });

  it("produces stable ids across calls with the same name", () => {
    const a1 = buildAgent({ name: "Same Name", handler: syncHandler });
    const a2 = buildAgent({ name: "Same Name", handler: syncHandler });
    expect(a1.agentId).toBe(a2.agentId);
  });

  it("rejects the removed onSignal / onEvaluate options", () => {
    expect(() =>
      buildAgent({
        name: "Test",
        handler: syncHandler,
        onSignal: () => ({ volunteer: true }),
      } as never),
    ).toThrow(/onSignal/);
    expect(() =>
      buildAgent({
        name: "Test",
        handler: syncHandler,
        onEvaluate: () => ({ confidence: 0.7 }),
      } as never),
    ).toThrow(/onEvaluate/);
  });
});

describe("handler adapter — sync vs async, 1-arg vs 2-arg", () => {
  it("wraps a sync handler", async () => {
    const agent = buildAgent({ autoNeeds: false, gjallarNotice: false, name: "Test", handler: syncHandler });
    await withServer(agent, async (base) => {
      const body = await postA2a(base, "hi");
      expect(body["result"]["artifacts"][0]["parts"][0]["text"]).toBe("sync: hi");
    });
  });

  it("wraps an async handler", async () => {
    const agent = buildAgent({ autoNeeds: false, gjallarNotice: false, name: "Test", handler: asyncHandler });
    await withServer(agent, async (base) => {
      const body = await postA2a(base, "hi");
      expect(body["result"]["artifacts"][0]["parts"][0]["text"]).toBe("async: hi");
    });
  });

  it("passes the ctx to a 2-arg handler", async () => {
    const agent = buildAgent({ autoNeeds: false, gjallarNotice: false, name: "Test", handler: asyncWithSession });
    await withServer(agent, async (base) => {
      const body = await postA2a(base, "hi");
      const text = body["result"]["artifacts"][0]["parts"][0]["text"] as string;
      expect(text.startsWith("async+ctx[")).toBe(true);
      expect(text.endsWith("]: hi")).toBe(true);
    });
  });

  it("coerces non-string handler returns via String()", async () => {
    const agent = buildAgent({ name: "Test", handler: () => 42 });
    await withServer(agent, async (base) => {
      const body = await postA2a(base, "hi");
      expect(body["result"]["artifacts"][0]["parts"][0]["text"]).toBe("42");
    });
  });
});

describe("end-to-end routes from a serve()-style build", () => {
  it("serves the card endpoint", async () => {
    const agent = buildAgent({
      name: "Bella Italia",
      description: "Italian restaurant",
      capabilities: ["reservations"],
      handler: syncHandler,
    });
    await withServer(agent, async (base) => {
      const resp = await fetch(`${base}/.well-known/gjallar.json`);
      expect(resp.status).toBe(200);
      const card = (await resp.json()) as Record<string, any>;
      expect(card["name"]).toBe("Bella Italia");
      expect(card["agent_id"]).toBe(agent.agentId);
      expect(card["capabilities"].map((c: Record<string, unknown>) => c["id"])).toEqual([
        "reservations",
      ]);
    });
  });

  it("returns a well-formed JSON-RPC envelope when the handler throws", async () => {
    const agent = buildAgent({
      name: "Test",
      handler: () => {
        throw new Error("boom");
      },
    });
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      // The key invariant: the client always gets a well-formed JSON-RPC
      // envelope back, never a transport-level 500.
      const body = await postA2a(base, "hi");
      expect(body["jsonrpc"]).toBe("2.0");
      expect(body["error"]["code"]).toBe(-32000);
      expect(body["error"]["message"]).toContain("Error");
      expect(JSON.stringify(body)).not.toContain("boom");
    });
  });
});

// ---------------------------------------------------------------------------
// Port resolution: explicit option → $PORT env var → 8080 fallback.
// PaaS hosts (Render / Railway / Cloud Run / Heroku) inject $PORT and require
// the app to listen on it; serve() must respect this without the operator
// editing the deploy file.
// ---------------------------------------------------------------------------

describe("port resolution", () => {
  it("reads $PORT when no port option is given", () => {
    expect(resolvePort(undefined, { PORT: "8081" })).toBe(8081);
  });

  it("falls back to 8080 when $PORT is unset", () => {
    expect(resolvePort(undefined, {})).toBe(8080);
  });

  it("explicit port option beats $PORT", () => {
    expect(resolvePort(9000, { PORT: "8081" })).toBe(9000);
  });

  it("explicit port 0 (ephemeral) is honored, not treated as unset", () => {
    expect(resolvePort(0, { PORT: "8081" })).toBe(0);
  });

  it("raises a friendly error on a non-integer $PORT", () => {
    expect(() => resolvePort(undefined, { PORT: "abc" })).toThrow(
      /PORT environment variable must be an integer/,
    );
  });

  it("serve() resolves $PORT from the real environment", async () => {
    const saved = process.env["PORT"];
    process.env["PORT"] = "0"; // ephemeral, so the test never collides
    const log = vi.spyOn(console, "log").mockImplementation(() => {});
    try {
      const server = await serve({
        name: "t",
        handler: async () => "ok",
        host: "127.0.0.1",
        logLevel: "warning",
      });
      const { port } = server.address() as AddressInfo;
      expect(port).toBeGreaterThan(0); // OS assigned an ephemeral port
      // Startup banner was printed.
      expect(log.mock.calls.some((c) => String(c[0]).includes("gjallar ·"))).toBe(true);
      // The served card is reachable on the resolved port.
      const resp = await fetch(`http://127.0.0.1:${port}/.well-known/gjallar.json`);
      expect(resp.status).toBe(200);
      await resp.text();
      server.closeAllConnections();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    } finally {
      if (saved === undefined) delete process.env["PORT"];
      else process.env["PORT"] = saved;
    }
  });
});

// ---------------------------------------------------------------------------
// Security convenience options + defineAgent (iteration 1 public surface).
// ---------------------------------------------------------------------------

describe("harness convenience options", () => {
  it("accepts security options and reflects them in the harness config", () => {
    const agent = buildAgent({
      name: "B",
      handler: () => "ok",
      signatureMode: "open",
      rateLimit: "10/min",
      maxMessageBytes: 1000,
    });
    expect(agent.harnessConfig!.signatureMode).toBe("open");
    expect(agent.harnessConfig!.rateLimit).toBe("10/min");
    expect(agent.harnessConfig!.maxMessageBytes).toBe(1000);
  });

  it("explicit null rateLimit DISABLES the guard", () => {
    const agent = buildAgent({ name: "B", handler: () => "ok", rateLimit: null });
    expect(agent.harnessConfig!.rateLimit).toBeNull();
  });

  it("explicit null maxMessageBytes DISABLES the guard", () => {
    const agent = buildAgent({ name: "B", handler: () => "ok", maxMessageBytes: null });
    expect(agent.harnessConfig!.maxMessageBytes).toBeNull();
  });

  it("omitting rateLimit keeps the secure default", () => {
    const agent = buildAgent({ name: "B", handler: () => "ok" });
    expect(agent.harnessConfig!.rateLimit).toBe("60/min");
    expect(agent.harnessConfig!.maxMessageBytes).toBe(262_144);
  });

  it("an explicit harness config wins, with option overrides on top", () => {
    const agent = buildAgent({
      name: "B",
      handler: () => "ok",
      harness: new HarnessConfig({ rateLimit: "5/min", maxOutputBytes: 128 }),
      signatureMode: "open",
    });
    expect(agent.harnessConfig!.rateLimit).toBe("5/min");
    expect(agent.harnessConfig!.maxOutputBytes).toBe(128);
    expect(agent.harnessConfig!.signatureMode).toBe("open");
  });

  it("publicUrl flows into the harness config (auto → strict path)", () => {
    const agent = buildAgent({
      name: "P",
      handler: syncHandler,
      publicUrl: "https://p.example.com",
    });
    expect(agent.harnessConfig!.publicUrl).toBe("https://p.example.com");
  });
});

// ---------------------------------------------------------------------------
// GJALLAR_PUBLIC_URL: a deployment flips the gate to strict without a code
// change. Explicit always wins; the env is read only when nothing names a URL.
// tests/setup.ts clears the variable before every test so a developer's shell
// cannot leak into the assertions below; each test that wants it stubs it.
// ---------------------------------------------------------------------------

describe("buildAgent — publicUrl from GJALLAR_PUBLIC_URL", () => {
  it("names the env var the tests stub", () => {
    expect(PUBLIC_URL_ENV).toBe("GJALLAR_PUBLIC_URL");
  });

  it("reads the env when no publicUrl option is given, and the gate goes strict", async () => {
    vi.stubEnv("GJALLAR_PUBLIC_URL", "https://env.example.com");
    const agent = buildAgent({ name: "E", handler: syncHandler });
    expect(agent.harnessConfig!.publicUrl).toBe("https://env.example.com");
    // Strict is observable, not just configured: an unsigned call is refused.
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const resp = await fetch(`${base}/a2a`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: "unsigned",
          method: "message/send",
          params: { message: { role: "ROLE_USER", parts: [{ text: "hi", mediaType: "text/plain" }] } },
        }),
      });
      expect([401, 403]).toContain(resp.status);
      await resp.text();
    });
  });

  it("stays in warn mode when the env is unset (unsigned calls answered)", async () => {
    const agent = buildAgent({ autoNeeds: false, gjallarNotice: false, name: "E", handler: syncHandler });
    expect(agent.harnessConfig!.publicUrl).toBeNull();
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const body = await postA2a(base, "hi");
      expect(body["result"]["artifacts"][0]["parts"][0]["text"]).toBe("sync: hi");
    });
  });

  it("treats an empty GJALLAR_PUBLIC_URL as unset", () => {
    vi.stubEnv("GJALLAR_PUBLIC_URL", "");
    const agent = buildAgent({ name: "E", handler: syncHandler });
    expect(agent.harnessConfig!.publicUrl).toBeNull();
  });

  it("an explicit publicUrl option beats the env", () => {
    vi.stubEnv("GJALLAR_PUBLIC_URL", "https://env.example.com");
    const agent = buildAgent({
      name: "E",
      handler: syncHandler,
      publicUrl: "https://explicit.example.com",
    });
    expect(agent.harnessConfig!.publicUrl).toBe("https://explicit.example.com");
  });

  it("a publicUrl on an explicit harness config beats the env", () => {
    vi.stubEnv("GJALLAR_PUBLIC_URL", "https://env.example.com");
    const agent = buildAgent({
      name: "E",
      handler: syncHandler,
      harness: new HarnessConfig({ publicUrl: "https://harness.example.com" }),
    });
    expect(agent.harnessConfig!.publicUrl).toBe("https://harness.example.com");
  });

  it("defineAgent's explicit publicUrl beats the env too", () => {
    vi.stubEnv("GJALLAR_PUBLIC_URL", "https://env.example.com");
    const agent = defineAgent({
      name: "E",
      brain: syncHandler,
      publicUrl: "https://explicit.example.com",
    });
    expect(agent.harnessConfig!.publicUrl).toBe("https://explicit.example.com");
  });

  it("logs one info line naming the env var as the source", () => {
    vi.stubEnv("GJALLAR_PUBLIC_URL", "https://env.example.com");
    const info = vi.spyOn(logger, "info");
    buildAgent({ name: "E", handler: syncHandler });
    const envLines = info.mock.calls.filter(([msg]) => msg.includes("GJALLAR_PUBLIC_URL"));
    expect(envLines).toHaveLength(1);
    expect(envLines[0]![0]).toContain("https://env.example.com");
  });

  it("does not log a source line when the URL came from the option", () => {
    const info = vi.spyOn(logger, "info");
    buildAgent({ name: "E", handler: syncHandler, publicUrl: "https://explicit.example.com" });
    expect(info.mock.calls.some(([msg]) => msg.includes("GJALLAR_PUBLIC_URL"))).toBe(false);
  });

  it("the source line reaches the console at info level", () => {
    vi.stubEnv("GJALLAR_PUBLIC_URL", "https://env.example.com");
    const log = vi.spyOn(console, "log").mockImplementation(() => {});
    setGjallarLogLevel("info");
    try {
      buildAgent({ name: "E", handler: syncHandler });
    } finally {
      setGjallarLogLevel("warning"); // module default
    }
    expect(log.mock.calls.some(([msg]) => String(msg).includes("GJALLAR_PUBLIC_URL"))).toBe(true);
  });
});

describe("DEFINE_AGENT_OPTION_KEYS", () => {
  it("is the runtime mirror of DefineAgentOptions (tsc pins the map)", () => {
    // The `satisfies` clause in simple.ts is what keeps this list honest; here
    // we only check the two keys CLI hints depend on and that it is frozen.
    expect(DEFINE_AGENT_OPTION_KEYS).toContain("actions");
    expect(DEFINE_AGENT_OPTION_KEYS).toContain("brain");
    expect(DEFINE_AGENT_OPTION_KEYS).not.toContain("capabilities");
    expect(Object.isFrozen(DEFINE_AGENT_OPTION_KEYS)).toBe(true);
    // Every listed key really is an option (a compile-time check, executed
    // at runtime here only so the file exercises the type).
    const probe: Partial<Record<keyof DefineAgentOptions, true>> = {};
    for (const key of DEFINE_AGENT_OPTION_KEYS) {
      probe[key as keyof DefineAgentOptions] = true;
    }
    expect(Object.keys(probe)).toEqual([...DEFINE_AGENT_OPTION_KEYS]);
  });
});

describe("defineAgent", () => {
  it("wires actions, publicUrl, and brain", () => {
    const agent = defineAgent({
      name: "Bella",
      publicUrl: "https://bella.example.com",
      actions: [new Action({ id: "menu", description: "Show the menu" })],
      brain: () => "ok",
    });
    expect(agent.harnessConfig!.publicUrl).toBe("https://bella.example.com");
    const cap = agent.getCard("https://bella.example.com").capabilities[0]!;
    expect(cap["id"]).toBe("menu");
    expect(cap["description"]).toBe("Show the menu");
  });
});

describe("a supplied harness keeps every field an option does not name", () => {
  // The simple API rebuilds a supplied harness to apply an option. A field
  // the rebuild forgot fell back to its default: taskHealth: null (switched
  // off) came back on, and a custom TaskHealth lost its settings.
  it("keeps taskHealth through the rebuild", () => {
    const off = buildAgent({
      name: "T", handler: () => "ok", rateLimit: "1/min",
      harness: new HarnessConfig({ taskHealth: null }),
    });
    expect(off.harnessConfig?.taskHealth).toBeNull();

    const custom = new HarnessConfig({ taskHealth: { minSpanS: 0 } });
    const kept = buildAgent({ name: "T", handler: () => "ok", harness: custom });
    expect(kept.harnessConfig?.taskHealth).toEqual(custom.taskHealth);
  });
});
