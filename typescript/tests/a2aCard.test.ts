/**
 * The A2A discovery card (Gjallar Card Profile v1) — mirrors the Python suite
 * `tests/test_a2a_card.py`.
 *
 * `buildA2ACard` turns the gjallar.json card into a standard A2A 1.0
 * AgentCard, served at `/.well-known/agent-card.json`. Both SDKs must emit the
 * same bytes for the same config, key order included: the shared fixture
 * `../tests/fixtures/a2a_card_hotel.json` is the Python SDK's output, and this
 * file holds the npm SDK to it.
 */

import { existsSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  A2A_CARD_PATH,
  CARD_EXTENSION_URI,
  a2aCardProblems,
  buildA2ACard,
} from "../src/a2aCard.js";
import { GjallarAgent } from "../src/agent.js";
import type { AgentCard } from "../src/agent.js";
import { CapabilitySpec } from "../src/capabilities.js";
import * as sdk from "../src/index.js";
import { buildAgent } from "../src/simple.js";

const HOTEL_FIXTURE = new URL("../../tests/fixtures/a2a_card_hotel.json", import.meta.url);

/** The fixture's config, exactly as the Python suite builds it. */
function hotelAgent(): GjallarAgent {
  return buildAgent({
    name: "Hotel Agent",
    description: "Finds hotels.",
    industry: "travel",
    capabilities: [
      {
        id: "hotel_search",
        name: "Hotel Search",
        description: "Finds hotels in a city.",
        tags: ["find a hotel"],
      },
      "budget_filtering",
    ],
    tags: ["accommodation"],
    location: { city: "Tokyo", region: null },
    publicUrl: "https://hotel.example.com",
    agentId: "e3307914-34a4-5031-bfae-d31ac26724cc",
    handler: () => "ok",
  });
}

/** A gjallar.json card as `getCard` returns it, declaring one capability,
 * with overrides. */
function card(over: Partial<Record<keyof AgentCard, unknown>> = {}): AgentCard {
  return {
    ...new GjallarAgent({
      name: "Bella",
      description: "Italian food.",
      capabilities: [{ id: "menu", name: "Menu" }],
    }).getCard("https://bella.example.com"),
    ...over,
  } as AgentCard;
}

const extensionOf = (a2a: Record<string, unknown>): Record<string, unknown> =>
  ((a2a["capabilities"] as Record<string, unknown>)["extensions"] as Array<Record<string, unknown>>)[0]!;

const paramsOf = (a2a: Record<string, unknown>): Record<string, unknown> =>
  extensionOf(a2a)["params"] as Record<string, unknown>;

describe("the profile's names", () => {
  it("pins the extension URI and the card path", () => {
    expect(CARD_EXTENSION_URI).toBe("https://gjallarai.com/a2a-ext/card/v1");
    expect(A2A_CARD_PATH).toBe("/.well-known/agent-card.json");
  });

  it("exports the helpers from the package root", () => {
    expect(sdk.buildA2ACard).toBe(buildA2ACard);
    expect(sdk.a2aCardProblems).toBe(a2aCardProblems);
    expect(sdk.CARD_EXTENSION_URI).toBe(CARD_EXTENSION_URI);
    expect(sdk.A2A_CARD_PATH).toBe(A2A_CARD_PATH);
  });
});

describe("the same bytes as the Python SDK", () => {
  it.skipIf(!existsSync(HOTEL_FIXTURE))("matches the shared fixture, key order included", () => {
    const expected: unknown = JSON.parse(readFileSync(HOTEL_FIXTURE, "utf-8"));
    expect(JSON.stringify(hotelAgent().getA2ACard(""))).toBe(JSON.stringify(expected));
  });

  it("the fixture exists (written by the Python suite)", () => {
    // Kept separate from the parity test so a missing fixture is a failure,
    // not a quiet skip.
    expect(existsSync(HOTEL_FIXTURE)).toBe(true);
  });
});

describe("buildA2ACard", () => {
  it("emits the AgentCard members in the profile's order", () => {
    expect(Object.keys(hotelAgent().getA2ACard(""))).toEqual([
      "name",
      "description",
      "supportedInterfaces",
      "version",
      "capabilities",
      "defaultInputModes",
      "defaultOutputModes",
      "skills",
    ]);
  });

  it("builds the hotel card member by member", () => {
    const a2a = hotelAgent().getA2ACard("");
    expect(a2a).toEqual({
      name: "Hotel Agent",
      description: "Finds hotels.",
      supportedInterfaces: [
        { url: "https://hotel.example.com/a2a", protocolBinding: "JSONRPC", protocolVersion: "1.0" },
      ],
      version: "1.0.0",
      capabilities: {
        streaming: false,
        pushNotifications: false,
        extensions: [
          {
            uri: CARD_EXTENSION_URI,
            description: "Gjallar registry metadata",
            required: false,
            params: {
              agentId: "e3307914-34a4-5031-bfae-d31ac26724cc",
              industry: "travel",
              location: { city: "Tokyo" },
              tags: ["accommodation"],
            },
          },
        ],
      },
      defaultInputModes: ["text/plain"],
      defaultOutputModes: ["text/plain"],
      skills: [
        {
          id: "hotel_search",
          name: "Hotel Search",
          description: "Finds hotels in a city.",
          tags: ["find a hotel"],
        },
        {
          id: "budget_filtering",
          name: "Budget Filtering",
          description: "Budget Filtering",
          tags: ["budget_filtering"],
        },
      ],
    });
  });

  it("orders the extension's members and each skill's members", () => {
    const a2a = hotelAgent().getA2ACard("");
    expect(Object.keys(extensionOf(a2a))).toEqual(["uri", "description", "required", "params"]);
    expect(Object.keys(paramsOf(a2a))).toEqual(["agentId", "industry", "location", "tags"]);
    for (const skill of a2a["skills"] as Array<Record<string, unknown>>) {
      expect(Object.keys(skill)).toEqual(["id", "name", "description", "tags"]);
    }
    expect(Object.keys((a2a["supportedInterfaces"] as object[])[0]!)).toEqual([
      "url",
      "protocolBinding",
      "protocolVersion",
    ]);
  });

  // `required: true` obliges every A2A client to send an A2A-Extensions
  // header or get -32008 on every call — the profile exists for those clients.
  it("never marks the extension required", () => {
    expect(extensionOf(buildA2ACard(card()))["required"]).toBe(false);
  });

  it("carries no field nothing reads", () => {
    const a2a = buildA2ACard(
      card({
        capabilities: [{ id: "x", name: "X", scopes: ["read"] }],
        languages: ["en", "ja"],
        pricing_model: "paid",
      }),
    );
    const text = JSON.stringify(a2a);
    for (const gone of ["languages", "pricing_model", "sla", "scopes", "gjallar", "endpoints", "agent_id"]) {
      expect(text).not.toContain(`"${gone}"`);
    }
  });

  it("does not change the card it reads", () => {
    const input = card({
      capabilities: [{ id: "x", name: "X", tags: ["t"] }],
      tags: ["a", ""],
      location: { city: "Tokyo", region: null },
    });
    const before = structuredClone(input);
    const a2a = buildA2ACard(input);
    expect(input).toEqual(before);
    // …and shares no array or object with it, so editing one cannot edit the other.
    (paramsOf(a2a)["tags"] as string[]).push("changed");
    ((a2a["skills"] as Array<Record<string, string[]>>)[0]!["tags"]!).push("changed");
    (paramsOf(a2a)["location"] as Record<string, unknown>)["city"] = "Osaka";
    expect(input).toEqual(before);
  });

  it("returns new objects on every call", () => {
    const input = card();
    const first = buildA2ACard(input);
    first.skills.length = 0;
    expect(buildA2ACard(input).skills).toHaveLength(1);
  });

  // The official SDK strips null, "", [] and {} before canonicalising, so a
  // signed card holding one would never verify.
  it.each<Partial<Record<keyof AgentCard, unknown>>>([
    {},
    { industry: "", location: { city: "" }, tags: [""] },
    { capabilities: [{ id: "x", name: "", description: "", tags: ["", null] }] },
    { industry: null, location: null, tags: null },
  ])("holds no empty value a signer would strip (%j)", (over) => {
    const empties: unknown[] = [];
    const walk = (node: unknown): void => {
      const children = Array.isArray(node) ? node : node !== null && typeof node === "object" ? Object.values(node) : [];
      for (const v of children) {
        const isEmpty =
          v === null || v === "" || (Array.isArray(v) && v.length === 0) ||
          (typeof v === "object" && v !== null && !Array.isArray(v) && Object.keys(v).length === 0);
        if (isEmpty) empties.push(v);
        walk(v);
      }
    };
    walk(buildA2ACard(card({ industry: "travel", ...over })));
    expect(empties).toEqual([]);
  });

  describe("provider", () => {
    it("is left out when the operator gave no url (getCard's default names only the agent)", () => {
      expect(buildA2ACard(card())).not.toHaveProperty("provider");
    });

    it.each<unknown>([null, "", "  ", 5, ["https://x.example"]])("is left out for a url of %j", (url) => {
      expect(buildA2ACard(card({ provider: { organization: "Acme", url } }))).not.toHaveProperty("provider");
    });

    it("is left out when the provider is not an object", () => {
      expect(buildA2ACard(card({ provider: "Acme" }))).not.toHaveProperty("provider");
      expect(buildA2ACard(card({ provider: null }))).not.toHaveProperty("provider");
    });

    it("sits between the interfaces and the version, organization first", () => {
      const a2a = buildA2ACard(card({ provider: { url: "https://acme.example", organization: "Acme" } }));
      expect(a2a["provider"]).toEqual({ organization: "Acme", url: "https://acme.example" });
      expect(Object.keys(a2a["provider"] as object)).toEqual(["organization", "url"]);
      expect(Object.keys(a2a).slice(2, 5)).toEqual(["supportedInterfaces", "provider", "version"]);
    });

    it.each<unknown>([undefined, null, ""])("names the agent when the organization is %j", (organization) => {
      const a2a = buildA2ACard(card({ provider: { organization, url: "https://acme.example" } }));
      expect(a2a["provider"]).toEqual({ organization: "Bella", url: "https://acme.example" });
    });

    it("drops the provider's other members", () => {
      const a2a = buildA2ACard(card({ provider: { url: "https://acme.example", email: "a@acme.example" } }));
      expect(a2a["provider"]).toEqual({ organization: "Bella", url: "https://acme.example" });
    });
  });

  it("falls back to version 1.0.0 when the card has none", () => {
    expect(buildA2ACard(card({ version: "" }))["version"]).toBe("1.0.0");
    expect(buildA2ACard(card({ version: null }))["version"]).toBe("1.0.0");
    expect(buildA2ACard(card({ version: "2.3.4" }))["version"]).toBe("2.3.4");
  });

  it("advertises the one JSON-RPC 1.0 interface, at the card's invoke URL", () => {
    expect(buildA2ACard(card())["supportedInterfaces"]).toEqual([
      { url: "https://bella.example.com/a2a", protocolBinding: "JSONRPC", protocolVersion: "1.0" },
    ]);
  });

  it("declares text in, text out, and no streaming or push", () => {
    const a2a = buildA2ACard(card());
    expect(a2a["defaultInputModes"]).toEqual(["text/plain"]);
    expect(a2a["defaultOutputModes"]).toEqual(["text/plain"]);
    const caps = a2a["capabilities"] as Record<string, unknown>;
    expect(Object.keys(caps)).toEqual(["streaming", "pushNotifications", "extensions"]);
    expect(caps["streaming"]).toBe(false);
    expect(caps["pushNotifications"]).toBe(false);
  });

  // The official SDK strips empty values before canonicalising a card, so a
  // signed card holding one would never verify.
  describe("params carry no empty value", () => {
    it("leaves out each member that has nothing to say", () => {
      const params = paramsOf(
        buildA2ACard(card({ agent_id: "", industry: null, location: null, tags: [] })),
      );
      expect(params).toEqual({});
    });

    it.each<unknown>(["", "   ", "\t\n", "\x1c\x85", null, 5, ["travel"]])("leaves out an industry of %j", (industry) => {
      expect(paramsOf(buildA2ACard(card({ industry })))).not.toHaveProperty("industry");
    });

    // Python's str.strip(): U+001C and U+0085 are whitespace there and not
    // to JavaScript's trim(); U+FEFF is the reverse.
    it("strips the industry as Python strips it", () => {
      expect(paramsOf(buildA2ACard(card({ industry: "  travel  " })))["industry"]).toBe("travel");
      expect(paramsOf(buildA2ACard(card({ industry: "\x85travel\x1c" })))["industry"]).toBe("travel");
      expect(paramsOf(buildA2ACard(card({ industry: "\ufefftravel" })))["industry"]).toBe("\ufefftravel");
    });

    it("keeps a location's filled members and drops the empty ones", () => {
      const location = { city: "Tokyo", region: null, country: "", zones: [], geo: {}, open: false, floor: 0 };
      expect(paramsOf(buildA2ACard(card({ location })))["location"]).toEqual({
        city: "Tokyo",
        open: false,
        floor: 0,
      });
    });

    it.each<unknown>([{}, { region: null, country: "" }, "Tokyo", ["Tokyo"]])(
      "leaves out a location of %j",
      (location) => {
        expect(paramsOf(buildA2ACard(card({ location })))).not.toHaveProperty("location");
      },
    );

    it("keeps only the non-empty string tags", () => {
      expect(paramsOf(buildA2ACard(card({ tags: ["a", "", 5, null, "b"] })))["tags"]).toEqual(["a", "b"]);
      expect(paramsOf(buildA2ACard(card({ tags: ["", null] })))).not.toHaveProperty("tags");
      expect(paramsOf(buildA2ACard(card({ tags: "a" })))).not.toHaveProperty("tags");
    });

    it("carries the agent id", () => {
      expect(paramsOf(buildA2ACard(card()))["agentId"]).toBe(
        new GjallarAgent({ name: "Bella" }).agentId,
      );
    });
  });

  describe("skills", () => {
    it("fills a capability's description from its name, and its tags from its id", () => {
      const a2a = buildA2ACard(card({ capabilities: [{ id: "menu", name: "Menu" }] }));
      expect(a2a["skills"]).toEqual([{ id: "menu", name: "Menu", description: "Menu", tags: ["menu"] }]);
    });

    it("names a capability by its id when its name is empty", () => {
      const a2a = buildA2ACard(card({ capabilities: [{ id: "menu", name: "" }] }));
      expect(a2a["skills"]).toEqual([{ id: "menu", name: "menu", description: "menu", tags: ["menu"] }]);
    });

    // Python's test_each_capability_is_a_skill_with_every_field_a2a_requires,
    // the same input: a tag that is not a string is dropped, not stringified.
    it("gives each capability every field A2A requires", () => {
      const a2a = buildA2ACard(
        card({
          capabilities: [
            { id: "a", name: "Alpha", description: "Does A.", tags: ["x", "", 3] },
            { id: "b", name: "", description: "", tags: [] },
            { id: "c" },
          ],
        }),
      );
      expect(a2a.skills).toEqual([
        { id: "a", name: "Alpha", description: "Does A.", tags: ["x"] },
        { id: "b", name: "b", description: "b", tags: ["b"] },
        { id: "c", name: "C", description: "C", tags: ["c"] },
      ]);
    });

    it("keeps only a capability's non-empty tags, and falls back to its id when none is left", () => {
      const a2a = buildA2ACard(
        card({
          capabilities: [
            { id: "a", name: "A", tags: ["x", "", "y"] },
            { id: "b", name: "B", tags: [""] },
          ],
        }),
      );
      const skills = a2a["skills"] as Array<Record<string, unknown>>;
      expect(skills[0]!["tags"]).toEqual(["x", "y"]);
      expect(skills[1]!["tags"]).toEqual(["b"]);
    });

    // A GjallarAgent constructed by hand may hold capabilities that never went
    // through buildAgent's normalizer.
    it("normalizes the capabilities again, so a bare string still becomes a skill", () => {
      const a2a = buildA2ACard(card({ capabilities: ["table_booking"] }));
      expect(a2a["skills"]).toEqual([
        { id: "table_booking", name: "Table Booking", description: "Table Booking", tags: ["table_booking"] },
      ]);
    });

    // Skipped before normalizing, so the normalizer never throws on one and
    // no skill carries an id the official parser refuses.
    it("skips every capability with no usable id", () => {
      const a2a = buildA2ACard(
        card({
          capabilities: [
            { name: "x" }, null, 5, { id: 5 }, { id: null }, { id: "  " }, { id: "\t" }, "", " ", ["menu"],
            "menu",
            { id: "book", name: "Book" },
          ],
        }),
      );
      expect(a2a.skills.map((skill) => skill.id)).toEqual(["menu", "book"]);
    });

    it("gives no skill when no capability has a usable id", () => {
      expect(buildA2ACard(card({ capabilities: [{ id: 5 }, null] })).skills).toEqual([]);
    });

    it("keeps only the string tags of a capability", () => {
      const a2a = buildA2ACard(card({ capabilities: [{ id: "a", tags: [2024, true] }, { id: "b", tags: [5, "deals"] }] }));
      expect(a2a.skills.map((skill) => skill.tags)).toEqual([["a"], ["deals"]]);
    });

    it("reads what the low-level GjallarAgent stores as it was given", () => {
      const agent = new GjallarAgent({
        name: "Low Level",
        capabilities: [
          "menu",
          new CapabilitySpec({ id: "book", description: "Books a table." }),
        ] as unknown as Array<Record<string, unknown>>,
      });
      expect(agent.getA2ACard("https://low.example.com").skills).toEqual([
        { id: "menu", name: "Menu", description: "Menu", tags: ["menu"] },
        { id: "book", name: "Book", description: "Books a table.", tags: ["book"] },
      ]);
    });

    // The registry reads either card into ONE record. gjallar.json with no
    // capabilities fails its capabilities check, so the A2A card must not
    // pass the same agent with a skill nobody declared.
    it.each<{ capabilities: unknown }>([{ capabilities: [] }, { capabilities: null }, { capabilities: undefined }])(
      "invents no skill when the card holds %j",
      ({ capabilities }) => {
      const a2a = buildA2ACard(card({ capabilities, industry: "travel" }));
      expect(a2a.skills).toEqual([]);
      },
    );

    it("gives a real agent that declares nothing no skill", () => {
      const agent = buildAgent({ name: "Hotel Agent", description: "Finds hotels.", industry: "travel", handler: () => "ok" });
      expect(agent.getA2ACard("https://h.example.com").skills).toEqual([]);
      expect(agent.getCard("https://h.example.com").capabilities).toEqual([]);
    });

    // The one empty value such a card carries, on purpose: the card is
    // incomplete, as its gjallar.json is, and says so rather than hiding it.
    it("carries skills: [] as its only empty value, and the validator names it", () => {
      const a2a = buildA2ACard(card({ capabilities: [], industry: null }));
      const empties = Object.entries(a2a).filter(([, v]) => Array.isArray(v) && v.length === 0);
      expect(empties).toEqual([["skills", []]]);
      expect(a2aCardProblems(a2a)).toEqual(["skills is missing or empty"]);
    });
  });
});

describe("getA2ACard", () => {
  it("is buildA2ACard over getCard, so the two cards cannot disagree", () => {
    const agent = hotelAgent();
    expect(agent.getA2ACard("")).toEqual(buildA2ACard(agent.getCard("")));
  });

  it("takes its invoke URL from the request when no public URL is declared", () => {
    const agent = new GjallarAgent({ name: "Local" });
    const url = (agent.getA2ACard("http://localhost:8080/")["supportedInterfaces"] as Array<Record<string, string>>)[0]!["url"];
    expect(url).toBe("http://localhost:8080/a2a");
  });

  it("keeps the mount prefix, as the gjallar.json card does", () => {
    const agent = buildAgent({ name: "Mounted", handler: () => "ok", publicUrl: "https://m.example.com" });
    const iface = (agent.getA2ACard("http://10.0.0.1:8080", "/svc")["supportedInterfaces"] as Array<
      Record<string, string>
    >)[0]!;
    expect(iface["url"]).toBe("https://m.example.com/svc/a2a");
    expect(iface["url"]).toBe(agent.getCard("http://10.0.0.1:8080", "/svc").endpoints.invoke);
  });
});

describe("a2aCardProblems", () => {
  /** A complete, valid card to break one member at a time. */
  const valid = (): Record<string, unknown> => buildA2ACard(card({ provider: { url: "https://acme.example" } }));

  it("finds nothing wrong with a card this SDK builds", () => {
    expect(a2aCardProblems(valid())).toEqual([]);
    expect(a2aCardProblems(hotelAgent().getA2ACard(""))).toEqual([]);
    expect(a2aCardProblems(buildA2ACard(card({ capabilities: [{ id: "x", name: "" }] })))).toEqual([]);
  });

  it("finds a card built from no capabilities incomplete, as the registry finds its gjallar.json", () => {
    expect(a2aCardProblems(buildA2ACard(card({ capabilities: [] })))).toEqual(["skills is missing or empty"]);
  });

  it.each<unknown>([null, [], "card", 5, true])("says a body of %j is not a JSON object", (body) => {
    expect(a2aCardProblems(body)).toEqual(["the card is not a JSON object"]);
  });

  it("names each missing required member, in a stable order", () => {
    expect(a2aCardProblems({})).toEqual([
      "name is missing or empty",
      "description is missing or empty",
      "version is missing or empty",
      "supportedInterfaces is missing or empty",
      "capabilities is not an object",
      "defaultInputModes is missing or empty",
      "defaultOutputModes is missing or empty",
      "skills is missing or empty",
    ]);
  });

  // verify prints the first problem, so the order is part of the output: the
  // card's own member order must not move it.
  it("keeps its order whatever order the card's members come in", () => {
    const broken = {
      provider: {},
      skills: [],
      defaultOutputModes: [],
      defaultInputModes: [],
      capabilities: null,
    };
    const reversed = Object.fromEntries(Object.entries(broken).reverse());
    expect(a2aCardProblems(reversed)).toEqual(a2aCardProblems(broken));
    expect(a2aCardProblems(broken).map((p) => p.split(" ")[0])).toEqual([
      "name",
      "description",
      "version",
      "supportedInterfaces",
      "capabilities",
      "defaultInputModes",
      "defaultOutputModes",
      "skills",
      "provider",
    ]);
  });

  it.each<[string, unknown, string]>([
    ["name", "", "name is missing or empty"],
    ["name", "   ", "name is missing or empty"],
    ["name", 5, "name is missing or empty"],
    ["name", null, "name is missing or empty"],
    ["description", "", "description is missing or empty"],
    ["version", "\t", "version is missing or empty"],
    ["capabilities", [], "capabilities is not an object"],
    ["capabilities", null, "capabilities is not an object"],
    ["capabilities", "streaming", "capabilities is not an object"],
    ["defaultInputModes", [], "defaultInputModes is missing or empty"],
    ["defaultOutputModes", "text/plain", "defaultOutputModes is missing or empty"],
    ["skills", [], "skills is missing or empty"],
    ["skills", {}, "skills is missing or empty"],
  ])("%s = %j: %s", (member, value, problem) => {
    expect(a2aCardProblems({ ...valid(), [member]: value })).toEqual([problem]);
  });

  it.each<unknown>([undefined, null, [], "https://x/a2a", {}])(
    "says only that supportedInterfaces is missing or empty for %j",
    (interfaces) => {
      expect(a2aCardProblems({ ...valid(), supportedInterfaces: interfaces })).toEqual([
        "supportedInterfaces is missing or empty",
      ]);
    },
  );

  it("names what each interface lacks, by index", () => {
    const problems = a2aCardProblems({
      ...valid(),
      supportedInterfaces: [
        { url: "https://a.example/a2a", protocolBinding: "JSONRPC", protocolVersion: "1.0" },
        { protocolBinding: " " },
        "not an interface",
      ],
    });
    expect(problems).toEqual([
      "supportedInterfaces[1] has no url",
      "supportedInterfaces[1] has no protocolBinding",
      "supportedInterfaces[1] has no protocolVersion",
      "supportedInterfaces[2] is not an object",
    ]);
  });

  const NO_JSONRPC = "supportedInterfaces has no JSONRPC 1.x entry, the only way Gjallar calls an agent";

  it.each<[string, string]>([
    ["GRPC", "1.0"],
    ["JSONRPC", "0.3"],
    ["JSONRPC", "10.0"],
    ["JSONRPC", "1"],
    ["jsonrpc", "1.0"],
  ])("refuses a card whose only interface is %s %s", (protocolBinding, protocolVersion) => {
    const problems = a2aCardProblems({
      ...valid(),
      supportedInterfaces: [{ url: "https://a.example", protocolBinding, protocolVersion }],
    });
    expect(problems).toEqual([NO_JSONRPC]);
  });

  it.each(["1.0", "1.2", "1.0.1"])("accepts JSONRPC %s among other interfaces", (protocolVersion) => {
    const problems = a2aCardProblems({
      ...valid(),
      supportedInterfaces: [
        { url: "https://a.example/grpc", protocolBinding: "GRPC", protocolVersion: "1.0" },
        { url: "https://a.example/a2a", protocolBinding: "JSONRPC", protocolVersion },
      ],
    });
    expect(problems).toEqual([]);
  });

  it("names what each skill lacks, by index", () => {
    const problems = a2aCardProblems({
      ...valid(),
      skills: [{ id: "a", name: "A", description: "A", tags: ["a"] }, { tags: [] }, 5],
    });
    expect(problems).toEqual([
      "skills[1] has no id",
      "skills[1] has no name",
      "skills[1] has no description",
      "skills[1] has no tags",
      "skills[2] is not an object",
    ]);
  });

  it.each(["id", "name", "description", "tags"])("a skill's %s must hold text", (member) => {
    for (const value of [null, "", [], [""], " "]) {
      const skill = { id: "a", name: "A", description: "Does A.", tags: ["a"], [member]: value };
      expect(a2aCardProblems({ ...valid(), skills: [skill] })).toEqual([`skills[0] has no ${member}`]);
    }
  });

  it.each<unknown>([{ url: "https://acme.example" }, { organization: "Acme" }, {}, "Acme", { organization: " ", url: "https://acme.example" }])(
    "says a provider of %j needs both members",
    (provider) => {
      expect(a2aCardProblems({ ...valid(), provider })).toEqual([
        "provider needs both an organization and a url",
      ]);
    },
  );

  it("reads a provider that is absent or null as none", () => {
    const { provider: _dropped, ...withoutProvider } = valid();
    expect(a2aCardProblems(withoutProvider)).toEqual([]);
    expect(a2aCardProblems({ ...withoutProvider, provider: null })).toEqual([]);
  });
});
