/**
 * Which card `gjallar publish` submits, and verify's footer naming it (0.32.0)
 * — mirrors the Python suite `tests/test_card_choice.py`.
 *
 * The rule (`card-choice.ts`): the standard A2A card when the agent serves a
 * complete one, else gjallar.json, else the standard path for the registry to
 * report on. The fallback exists because the CLI and the deployed agent are
 * upgraded separately — a new CLI must still publish an agent that runs an SDK
 * older than 0.31.0, which serves gjallar.json alone.
 */

import { once } from "node:events";
import type { AddressInfo } from "node:net";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { A2A_CARD_PATH, buildA2ACard } from "../src/a2aCard.js";
import type { AgentCard } from "../src/agent.js";
import { GJALLAR_CARD_PATH, cardUrl, cardUrls, chooseCard } from "../src/commands/card-choice.js";
import { cmdPublish, existingRegistration } from "../src/commands/publish.js";
import type { CardGet } from "../src/commands/verify-a2a-card.js";
import { printReadyToPublish } from "../src/commands/verify-report.js";
import { createGjallarApp } from "../src/server.js";
import { buildAgent } from "../src/simple.js";

const BASE = "https://bella.example.com";
const A2A_URL = `${BASE}${A2A_CARD_PATH}`;
const LEGACY_URL = `${BASE}${GJALLAR_CARD_PATH}`;

const LEGACY_CARD = {
  name: "Bella",
  description: "Books a table at Bella.",
  version: "1.0.0",
  capabilities: [{ id: "book", name: "Book" }],
  endpoints: { invoke: `${BASE}/a2a` },
};

const a2aCard = (): Record<string, unknown> =>
  buildA2ACard(LEGACY_CARD as unknown as AgentCard) as unknown as Record<string, unknown>;

type Answer = { status: number; body: string } | Error;

const json = (status: number, body: unknown): Answer => ({ status, body: JSON.stringify(body) });

/** An `httpGet` answering each URL from `routes`; anything else 404s. */
function serving(routes: Record<string, Answer>): CardGet & { seen: string[] } {
  const seen: string[] = [];
  const get = (async (url: string) => {
    seen.push(url);
    const answer = routes[url] ?? json(404, { detail: "Not Found" });
    if (answer instanceof Error) throw answer;
    return { status: answer.status, text: async () => answer.body };
  }) as CardGet & { seen: string[] };
  get.seen = seen;
  return get;
}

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
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("chooseCard", () => {
  it("submits a complete A2A card and never fetches gjallar.json", async () => {
    const card = a2aCard();
    const get = serving({ [A2A_URL]: json(200, card) });

    const chosen = await chooseCard(BASE, { httpGet: get });

    expect(chosen).toEqual({ url: A2A_URL, card, capabilities: card["skills"], reason: "" });
    expect(get.seen).toEqual([A2A_URL]);
  });

  it("publishes an agent on an SDK older than 0.31 with gjallar.json", async () => {
    const chosen = await chooseCard(BASE, { httpGet: serving({ [LEGACY_URL]: json(200, LEGACY_CARD) }) });

    expect(chosen.url).toBe(LEGACY_URL);
    expect(chosen.capabilities).toEqual(LEGACY_CARD.capabilities);
    expect(chosen.reason).toBe("");
  });

  it("falls back from an incomplete A2A card to a served gjallar.json", async () => {
    const card = a2aCard();
    delete card["skills"];
    const get = serving({ [A2A_URL]: json(200, card), [LEGACY_URL]: json(200, LEGACY_CARD) });

    expect((await chooseCard(BASE, { httpGet: get })).url).toBe(LEGACY_URL);
  });

  it("submits an incomplete A2A card alone for the registry to judge", async () => {
    const card = a2aCard();
    delete card["description"];

    const chosen = await chooseCard(BASE, { httpGet: serving({ [A2A_URL]: json(200, card) }) });

    expect(chosen.url).toBe(A2A_URL);
    expect(chosen.capabilities).toEqual(card["skills"]);
  });

  it("reads an A2A card without skills as declaring nothing, not as unreadable", async () => {
    const card = a2aCard();
    delete card["skills"];

    const chosen = await chooseCard(BASE, { httpGet: serving({ [A2A_URL]: json(200, card) }) });

    expect([chosen.url, chosen.capabilities, chosen.reason]).toEqual([A2A_URL, [], ""]);
  });

  it("never reads the A2A capabilities object as the capability list", async () => {
    const chosen = await chooseCard(BASE, { httpGet: serving({ [A2A_URL]: json(200, a2aCard()) }) });

    expect((chosen.capabilities as Array<{ id: string }>).map((s) => s.id)).toEqual(["book"]);
  });

  it("submits the standard path and names both reasons when neither card is served", async () => {
    const get = serving({
      [A2A_URL]: { status: 500, body: "" },
      [LEGACY_URL]: new TypeError("fetch failed"),
    });

    const chosen = await chooseCard(BASE, { httpGet: get });

    expect(chosen.url).toBe(A2A_URL);
    expect(chosen.card).toBeNull();
    expect(chosen.capabilities).toBeNull();
    expect(chosen.reason).toContain(`${A2A_CARD_PATH}: HTTP 500`);
    expect(chosen.reason).toContain(`${GJALLAR_CARD_PATH}: TypeError: fetch failed`);
  });

  it.each([
    [{ status: 200, body: "{not json" }, "invalid JSON: "],
    [json(200, ["not", "an", "object"]), "card is not a JSON object"],
  ])("says why an A2A card is unreadable", async (answer, reason) => {
    const chosen = await chooseCard(BASE, { httpGet: serving({ [A2A_URL]: answer }) });

    expect(chosen.url).toBe(A2A_URL);
    expect(chosen.reason).toContain(`${A2A_CARD_PATH}: ${reason}`);
  });

  it("reports a capability list that is not a list", async () => {
    const get = serving({ [LEGACY_URL]: json(200, { ...LEGACY_CARD, capabilities: "book" }) });

    const chosen = await chooseCard(BASE, { httpGet: get });

    expect([chosen.url, chosen.capabilities, chosen.reason]).toEqual([
      LEGACY_URL,
      null,
      "card 'capabilities' is not a list",
    ]);
  });

  it("does not double up a trailing slash", async () => {
    const get = serving({ [A2A_URL]: json(200, a2aCard()) });

    expect((await chooseCard(`${BASE}/`, { httpGet: get })).url).toBe(A2A_URL);
  });

  it("names both cards of one agent", () => {
    expect(cardUrls(`${BASE}/`)).toEqual([A2A_URL, LEGACY_URL]);
    expect(cardUrl(BASE, true)).toBe(A2A_URL);
    expect(cardUrl(BASE, false)).toBe(LEGACY_URL);
  });

  it("publishes an SDK agent with an A2A card declaring what its gjallar.json does", async () => {
    const server = createGjallarApp(
      buildAgent({
        name: "Bella",
        description: "Books a table at Bella.",
        capabilities: ["reservations", "menu"],
        handler: () => "ok",
      }),
    ).listen(0, "127.0.0.1");
    await once(server, "listening");
    const { port } = server.address() as AddressInfo;
    const base = `http://127.0.0.1:${port}`;
    try {
      const chosen = await chooseCard(base);
      const legacy = (await (await fetch(`${base}${GJALLAR_CARD_PATH}`)).json()) as {
        name: string;
        capabilities: Array<{ id: string }>;
      };

      expect(chosen.url).toBe(`${base}${A2A_CARD_PATH}`);
      expect((chosen.capabilities as Array<{ id: string }>).map((s) => s.id)).toEqual(
        legacy.capabilities.map((c) => c.id),
      );
      expect(chosen.card?.["name"]).toBe(legacy.name);
    } finally {
      server.closeAllConnections();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});

describe("cmdPublish submits the card it chose", () => {
  function stubAgentAndRegistry(cards: Record<string, unknown>): { submitted: unknown[] } {
    const state = { submitted: [] as unknown[] };
    vi.stubGlobal("fetch", (async (input: string | URL, init?: RequestInit) => {
      const url = String(input);
      if (url in cards) {
        return new Response(JSON.stringify(cards[url]), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (url === `${BASE}/a2a`) {
        return new Response(JSON.stringify({ jsonrpc: "2.0", error: { code: -32001 } }), { status: 401 });
      }
      if (url === "http://api.internal/api/v1/registry/apply") {
        state.submitted.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ id: "reg-2", status: "active", agent_id: "a-1" }), {
          status: 201,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ detail: "Not Found" }), { status: 404 });
    }) as typeof fetch);
    return state;
  }

  it.each([
    ["an agent serving a complete A2A card", { [A2A_URL]: a2aCard(), [LEGACY_URL]: LEGACY_CARD }, A2A_URL],
    ["an agent serving gjallar.json alone", { [LEGACY_URL]: LEGACY_CARD }, LEGACY_URL],
  ])("%s", async (_label, cards, expected) => {
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    const state = stubAgentAndRegistry(cards);

    const rc = await cmdPublish({ url: `${BASE}/`, email: "a@b.com" });

    expect(rc).toBe(0);
    expect(state.submitted).toEqual([
      { agent_card_url: expected, contact_email: "a@b.com", business_name: "Bella" },
    ]);
  });

  it("names the URL being submitted when no card can be read", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "http://api.internal");
    stubAgentAndRegistry({});

    await cmdPublish({ url: BASE, email: "a@b.com" });

    const out = written.join("");
    expect(out).toContain("could not read your card to check what it declares");
    expect(out).toContain(`Publishing continues with ${A2A_URL}`);
  });
});

describe("existingRegistration", () => {
  it.each([A2A_URL, LEGACY_URL, `${LEGACY_URL}/`])(
    "treats a listing made with either card as this agent (%s)",
    async (registered) => {
      vi.stubGlobal("fetch", (async () =>
        new Response(JSON.stringify([{ agent_card_url: registered, status: "active", id: "reg-1" }]), {
          status: 200,
        })) as typeof fetch);
      // Signed in through tests/setup.ts's GJALLAR_API_TOKEN.
      const row = await existingRegistration(BASE, "a@b.com");

      expect(row?.id).toBe("reg-1");
    },
  );
});

describe("printReadyToPublish", () => {
  it.each([
    [true, A2A_URL],
    [false, LEGACY_URL],
  ])("names the card publish would submit (complete A2A card: %s)", (complete, url) => {
    printReadyToPublish(BASE, complete);

    const lines = written.join("").split("\n");
    expect(lines).toContain(`      ${url}`);
    expect(lines).toContain(`      gjallar publish ${BASE} --email you@example.com`);
  });
});

describe("the duplicate pre-check says when it could not run", () => {
  it.each([
    ["a transport error", () => Promise.reject(new TypeError("fetch failed")), "TypeError"],
    ["a 503", async () => new Response("down", { status: 503 }), "HTTP 503"],
    ["an unreadable answer", async () => new Response("{not json", { status: 200 }), "unreadable answer"],
    ["an unexpected answer", async () => new Response(JSON.stringify({ rows: [] }), { status: 200 }), "unexpected answer"],
  ])("%s is said and never blocks", async (_label, answer, reason) => {
    vi.stubGlobal("fetch", answer as unknown as typeof fetch);

    expect(await existingRegistration(BASE, "a@b.com")).toBeNull();
    const out = written.join("");
    expect(out).toContain(`could not check whether this agent is already listed (${reason})`);
    expect(out).toContain("Publishing continues.");
  });

  it("says nothing when signed out, because publish refuses anyway", async () => {
    vi.stubEnv("GJALLAR_API_TOKEN", "");
    vi.stubEnv("XDG_CONFIG_HOME", "/nonexistent-gjallar-test-config");
    vi.stubGlobal("fetch", (() => Promise.reject(new TypeError("fetch failed"))) as unknown as typeof fetch);

    expect(await existingRegistration(BASE, "a@b.com")).toBeNull();
    expect(written.join("")).toBe("");
  });
});

describe("a card behind a redirect", () => {
  it("is not followed, so a redirected A2A card falls back to gjallar.json as in Python", async () => {
    const { createServer } = await import("node:http");
    const server = createServer((req, res) => {
      if (req.url === A2A_CARD_PATH) {
        res.writeHead(302, { location: "/elsewhere.json" }).end();
      } else if (req.url === "/elsewhere.json") {
        res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify(a2aCard()));
      } else if (req.url === GJALLAR_CARD_PATH) {
        res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify(LEGACY_CARD));
      } else {
        res.writeHead(404).end();
      }
    }).listen(0, "127.0.0.1");
    await once(server, "listening");
    const { port } = server.address() as AddressInfo;
    const base = `http://127.0.0.1:${port}`;
    try {
      const chosen = await chooseCard(base);

      // The registry does not follow redirects either (safe_http), so the
      // redirected card is one it could not read.
      expect(chosen.url).toBe(`${base}${GJALLAR_CARD_PATH}`);
    } finally {
      server.closeAllConnections();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});
