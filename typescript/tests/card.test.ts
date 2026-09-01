/**
 * GjallarAgent card emission + dispatch tests — mirrors Python's
 * tests/test_card.py plus the agent-level parts of tests/test_simple.py
 * (handler dispatch, onInvoke legacy adapter).
 *
 * The buildAgent capability wiring (normalize → agent.capabilities +
 * is reproduced locally via `buildTestAgent` because `src/simple.ts` is owned
 * by another workstream.
 */

import { describe, expect, it } from "vitest";
import { GjallarAgent, stableAgentId } from "../src/agent.js";
import {
  Action,
  CapabilitySpec,
  normalizeCapabilities,
  type CapabilityInput,
} from "../src/capabilities.js";
import type { InvokeRequest, InvokeResponse } from "../src/models.js";

/** Mirror of Python `json.dumps(x, sort_keys=True)` for byte-identity checks. */
function sortedStringify(value: unknown): string {
  return JSON.stringify(value, (_key, v: unknown) =>
    v !== null && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(
          Object.entries(v as Record<string, unknown>).sort(([a], [b]) =>
            a < b ? -1 : a > b ? 1 : 0,
          ),
        )
      : v,
  );
}

/** Mirror of Python build_agent's capability wiring (simple.py). */
function buildTestAgent(name: string, caps: readonly CapabilityInput[]): GjallarAgent {
  const card = normalizeCapabilities(caps);
  return new GjallarAgent({ name, capabilities: card });
}

// --- stableAgentId: must be byte-identical to Python's _stable_agent_id -----

describe("stableAgentId", () => {
  it("produces the exact uuid5 values Python produces", () => {
    // Reference values computed against the real Python SDK:
    //   ../.venv/bin/python -c "from gjallar.agent import _stable_agent_id; \
    //     print(_stable_agent_id('Test')); print(_stable_agent_id(\"Mario's Pizza\")); \
    //     print(_stable_agent_id('Bella Italia'))"
    expect(stableAgentId("Test")).toBe("4a2b0e9e-a335-5e63-959d-03b12a906545");
    expect(stableAgentId("Mario's Pizza")).toBe("916feedd-8b5b-5aa7-81c5-066e34b95047");
    expect(stableAgentId("Bella Italia")).toBe("3be2dfd1-b63d-5b31-8dfd-23adf3cdb4ba");
  });

  it("is deterministic by name", () => {
    const a1 = new GjallarAgent({ name: "Same Name" });
    const a2 = new GjallarAgent({ name: "Same Name" });
    expect(a1.agentId).toBe(a2.agentId);
  });

  it("is the agent default; explicit agentId wins; empty string falls back", () => {
    expect(new GjallarAgent({ name: "Test" }).agentId).toBe(stableAgentId("Test"));
    expect(new GjallarAgent({ name: "Test", agentId: "custom-id" }).agentId).toBe("custom-id");
    // Python `agent_id or _stable_agent_id(name)` — "" is falsy.
    expect(new GjallarAgent({ name: "Test", agentId: "" }).agentId).toBe(stableAgentId("Test"));
  });
});

// --- card shape --------------------------------------------------------------

describe("getCard", () => {
  it("emits the exact default card shape (wire keys verbatim)", () => {
    const agent = new GjallarAgent({ name: "Test" });
    expect(agent.getCard("https://example.com")).toEqual({
      gjallar: "1.0",
      agent_id: stableAgentId("Test"),
      name: "Test",
      description: "Test agent on Gjallar",
      industry: null,
      capabilities: [],
      tags: [],
      location: null,
      languages: ["en"],
      pricing_model: "free",
      version: "1.0.0",
      provider: { organization: "Test" },
      endpoints: { invoke: "https://example.com/a2a" },
      sla: { evaluate_timeout_ms: 10000, invoke_timeout_ms: 120000 },
    });
  });

  it("defaults description; falls back for empty languages; keeps explicit fields", () => {
    const agent = new GjallarAgent({
      name: "Bella",
      description: "",
      languages: [],
      industry: "restaurant",
      pricingModel: "subscription",
      version: "2.0.0",
    });
    const card = agent.getCard();
    expect(card.description).toBe("Bella agent on Gjallar");
    expect(card.languages).toEqual(["en"]);
    expect(card.industry).toBe("restaurant");
    expect(card.pricing_model).toBe("subscription");
    expect(card.version).toBe("2.0.0");
  });

  it("uses a passed provider verbatim, but an empty one falls back", () => {
    const withProvider = new GjallarAgent({
      name: "T",
      provider: { organization: "Acme Corp", url: "https://acme.example" },
    });
    expect(withProvider.getCard().provider).toEqual({
      organization: "Acme Corp",
      url: "https://acme.example",
    });
    // Python `self.provider or {...}` — {} is falsy.
    const emptyProvider = new GjallarAgent({ name: "T", provider: {} });
    expect(emptyProvider.getCard().provider).toEqual({ organization: "T" });
  });

  it("has only the invoke endpoint", () => {
    const agent = new GjallarAgent({ name: "Test", capabilities: [{ id: "x", name: "X" }] });
    const card = agent.getCard("https://example.com");
    expect(card.endpoints).toEqual({ invoke: "https://example.com/a2a" });
  });

  it("endpoints.invoke points at /a2a with a trailing-slash base", () => {
    const agent = new GjallarAgent({ name: "Test" });
    const card = agent.getCard("https://example.com/");
    expect(card.endpoints.invoke).toBe("https://example.com/a2a");
  });

  it("does not include legacy endpoint keys", () => {
    const agent = new GjallarAgent({ name: "Test" });
    const card = agent.getCard("https://example.com");
    for (const legacy of ["signal", "evaluate", "health", "report"]) {
      expect(legacy in card.endpoints).toBe(false);
    }
  });

  // Agents in the wild deploy under all kinds of base URLs. These cases lock
  // the contract: strip trailing "/" then concatenate "/a2a" is correct for
  // ports, IPv6 hosts, and path prefixes.
  it.each([
    ["http://localhost:8080", "http://localhost:8080/a2a"],
    ["http://localhost:8080/", "http://localhost:8080/a2a"],
    ["http://[::1]:8080", "http://[::1]:8080/a2a"],
    ["http://[::1]:8080/", "http://[::1]:8080/a2a"],
    ["https://example.com:9443", "https://example.com:9443/a2a"],
    ["https://example.com/agents", "https://example.com/agents/a2a"],
    ["https://example.com/agents/", "https://example.com/agents/a2a"],
  ])("invoke URL for base %s", (baseUrl, expectedInvoke) => {
    const agent = new GjallarAgent({ name: "Test" });
    expect(agent.getCard(baseUrl).endpoints.invoke).toBe(expectedInvoke);
  });
});

// --- Seam-B guards: builder-local metadata never leaks onto the card ---------

describe("card vs capability registry (Seam B)", () => {
  it("a spec declaration emits the same card as a bare string", () => {
    const plain = buildTestAgent("Bella", ["reservations"]).getCard("https://x.com");
    const rich = buildTestAgent("Bella", [
      new CapabilitySpec({ id: "reservations" }),
    ]).getCard("https://x.com");
    expect(sortedStringify(rich)).toBe(sortedStringify(plain));
    // `behavior` and then `probe` were both builder-local fields that had to
    // be kept off the wire; both are gone from the SDK now. The rule they
    // shared survives them: a richer declaration form may add card COPY,
    // never builder-local fields.
    expect(JSON.stringify(rich)).not.toContain("behavior");
    expect(JSON.stringify(rich)).not.toContain("probe");
  });

  it("card carries Action scopes but never price", () => {
    const agent = buildTestAgent("Bella", [
      new Action({ id: "book", scopes: ["calendar:write"] }),
    ]);
    const cap = agent.getCard("https://x.com").capabilities[0] as Record<string, unknown>;
    expect(cap["scopes"]).toEqual(["calendar:write"]);
    expect("price" in cap).toBe(false); // pricing removed — never emitted on the card
  });

  it("spec-only Action agent card is unchanged vs plain", () => {
    const plain = buildTestAgent("B", ["menu"]).getCard("https://x.com");
    const specOnly = buildTestAgent("B", [
      new Action({ id: "menu" }),
    ]).getCard("https://x.com");
    expect(sortedStringify(specOnly)).toBe(sortedStringify(plain));
  });
});

// --- handler dispatch --------------------------------------------------------

describe("handler dispatch", () => {
  it("handleInvoke without a handler returns the fallback message", () => {
    const agent = new GjallarAgent({ name: "Test" });
    expect(agent.handleInvoke("hi", { contextId: "", taskId: "" })).toBe(
      "Agent Test received: hi (no handler registered)",
    );
  });

  it("invoke registers the handler and returns it (decorator parity)", async () => {
    const agent = new GjallarAgent({ name: "Test" });
    const fn = (message: string) => `sync: ${message}`;
    expect(agent.invoke(fn)).toBe(fn);
    expect(await agent.handleInvoke("hi", { contextId: "s-1", taskId: "t-1" })).toBe("sync: hi");
  });

  it("async handlers are dispatched with the ctx", async () => {
    const agent = new GjallarAgent({ name: "Test" });
    agent.invoke(async (message, ctx) => `async+ctx[${ctx.contextId}]: ${message}`);
    expect(await agent.handleInvoke("hi", { contextId: "abc", taskId: "t" })).toBe(
      "async+ctx[abc]: hi",
    );
  });

  it("handleEvalInvoke routes to the eval handler when registered", async () => {
    const agent = new GjallarAgent({ name: "Test" });
    agent.invoke(() => "main");
    agent.registerEvalHandler(() => "cheap eval");
    expect(await agent.handleEvalInvoke("rate this", { contextId: "s", taskId: "t" })).toBe(
      "cheap eval",
    );
    // The main handler is untouched.
    expect(await agent.handleInvoke("task", { contextId: "s", taskId: "t" })).toBe("main");
  });

  it("handleEvalInvoke falls back to the main handler when none registered", async () => {
    const agent = new GjallarAgent({ name: "Test" });
    agent.invoke((message) => `main: ${message}`);
    expect(await agent.handleEvalInvoke("rate this", { contextId: "s", taskId: "t" })).toBe(
      "main: rate this",
    );
  });
});

// --- onInvoke legacy adapter (test_simple.py) --------------------------------

describe("onInvoke legacy adapter", () => {
  it("translates InvokeRequest/InvokeResponse to (message, ctx) -> string", async () => {
    const agent = new GjallarAgent({ name: "T", capabilities: [{ id: "x" }] });
    const captured: Record<string, unknown> = {};

    agent.onInvoke((req: InvokeRequest): InvokeResponse => {
      captured["message"] = req.message;
      captured["sessionId"] = req.sessionId;
      return { response: `echo: ${req.message}`, sessionId: req.sessionId };
    });

    const result = await agent.handleInvoke("hello world", { contextId: "sess-99", taskId: "t-1" });
    expect(result).toBe("echo: hello world");
    expect(captured).toEqual({ message: "hello world", sessionId: "sess-99" });
  });

  it("tolerates a plain string return", async () => {
    const agent = new GjallarAgent({ name: "T", capabilities: [{ id: "x" }] });
    agent.onInvoke(() => "just a string");
    expect(await agent.handleInvoke("hi", { contextId: "s", taskId: "" })).toBe("just a string");
  });

  it("coerces other return types to string", async () => {
    const agent = new GjallarAgent({ name: "T" });
    agent.onInvoke(() => 42);
    expect(await agent.handleInvoke("hi", { contextId: "s", taskId: "" })).toBe("42");
  });
});

/**
 * publicUrl wins over the request-derived baseUrl — mirrors Python's
 * tests/test_card.py "public_url wins over the request-derived base_url".
 *
 * Behind a TLS-terminating proxy the container is reached over plain http, so
 * a card built from the request advertises http:// and fails registration.
 * rootPath is the mount prefix: an origin-only publicUrl keeps it, one that
 * already carries a path is taken whole.
 */
describe("publicUrl overrides the request-derived baseUrl", () => {
  const withPublicUrl = (publicUrl: string | null) => {
    const agent = new GjallarAgent({ name: "Bella", capabilities: [{ id: "menu" }] });
    agent.harnessConfig = { publicUrl } as never;
    return agent;
  };

  it("overrides what a TLS-terminating proxy hands the app", () => {
    const card = withPublicUrl("https://bella.example.com").getCard("http://10.0.0.7:8080");
    expect(card.endpoints.invoke).toBe("https://bella.example.com/a2a");
  });

  it("does not double a trailing slash", () => {
    const card = withPublicUrl("https://bella.example.com/").getCard("http://x");
    expect(card.endpoints.invoke).toBe("https://bella.example.com/a2a");
  });

  it("falls back to baseUrl when no publicUrl is set", () => {
    const agent = new GjallarAgent({ name: "Bella", capabilities: [{ id: "menu" }] });
    expect(agent.getCard("http://127.0.0.1:8080").endpoints.invoke).toBe(
      "http://127.0.0.1:8080/a2a",
    );
  });

  it("keeps the mount prefix for an origin-only publicUrl", () => {
    const card = withPublicUrl("https://host.example.com").getCard("http://x", "/svc");
    expect(card.endpoints.invoke).toBe("https://host.example.com/svc/a2a");
  });

  it("does not apply the prefix twice when publicUrl already carries the path", () => {
    const card = withPublicUrl("https://host.example.com/svc").getCard("http://x", "/svc");
    expect(card.endpoints.invoke).toBe("https://host.example.com/svc/a2a");
  });
});

/**
 * rootPath must be reachable on Node. Python reads the mount prefix off the
 * ASGI scope; a bare node:http server has no such channel, so it is declared
 * on HarnessConfig and threaded through serve(). Without that wiring the
 * rootPath parameter existed but nothing ever supplied it — a documented
 * feature that was inert on this SDK.
 */
describe("rootPath is wired through on Node", () => {
  it("is carried on HarnessConfig and reaches the card", () => {
    const agent = new GjallarAgent({ name: "Bella", capabilities: [{ id: "menu" }] });
    agent.harnessConfig = { publicUrl: "https://host.example.com", rootPath: "/svc" } as never;
    expect(agent.getCard("http://x", agent.harnessConfig?.rootPath ?? "").endpoints.invoke).toBe(
      "https://host.example.com/svc/a2a",
    );
  });

  it("defaults to no prefix when unset", () => {
    const agent = new GjallarAgent({ name: "Bella", capabilities: [{ id: "menu" }] });
    agent.harnessConfig = { publicUrl: "https://host.example.com" } as never;
    expect(agent.getCard("http://x", agent.harnessConfig?.rootPath ?? "").endpoints.invoke).toBe(
      "https://host.example.com/a2a",
    );
  });
});
