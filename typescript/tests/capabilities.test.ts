/**
 * Verifiable-capability primitive tests — mirrors the assertion/normalization
 * parts of Python's tests/test_capability_probes.py, tests/test_actions.py,
 * and the capability-normalization parts of tests/test_simple.py.
 */

import { describe, expect, it } from "vitest";
import {
  Action,
  Assertion,
  CapabilitySpec,
  CapabilityState,
  Probe,
  Rubric,
  RubricDimension,
  normalizeCapabilities,
} from "../src/capabilities.js";

// --- state + assertions ------------------------------------------------------

describe("CapabilityState", () => {
  it("has the exact Python wire values", () => {
    expect(CapabilityState.NOT_STARTED).toBe("not_started");
    expect(CapabilityState.ACTIVE).toBe("active");
    expect(CapabilityState.PASSING).toBe("passing");
    expect(CapabilityState.FAILING).toBe("failing");
    expect(CapabilityState.UNVERIFIABLE).toBe("unverifiable");
  });
});

describe("Assertion", () => {
  it("contains is case-insensitive by default", () => {
    const a = Assertion.contains("Confirm");
    const [ok] = a.check("Your table is CONFIRMED");
    expect(ok).toBe(true);
    const [ok2, detail2] = a.check("sorry, fully booked");
    expect(ok2).toBe(false);
    expect(detail2.toLowerCase()).toContain("confirm");
  });

  it("contains failure detail matches the Python repr wording", () => {
    const a = Assertion.contains("Confirm");
    expect(a.check("nope")[1]).toBe("expected to contain 'Confirm'");
  });

  it("contains supports case-sensitive matching", () => {
    const a = Assertion.contains("Confirm", { caseInsensitive: false });
    expect(a.check("confirmed")[0]).toBe(false);
    expect(a.check("Confirmed")[0]).toBe(true);
  });

  it("regex, predicate, and jsonSchema factories work", () => {
    expect(Assertion.regex("\\d{4}").check("ref 2026")[0]).toBe(true);
    expect(Assertion.predicate((r) => r.startsWith("OK")).check("OK done")[0]).toBe(true);
    expect(
      Assertion.jsonSchema({ type: "object", required: ["id"] }).check('{"id": 1}')[0],
    ).toBe(true);
    expect(
      Assertion.jsonSchema({ type: "object", required: ["id"] }).check('{"x": 1}')[0],
    ).toBe(false);
  });

  it("regex failure detail names the pattern", () => {
    expect(Assertion.regex("\\d{4}").check("ref abc")[1]).toBe("expected to match /\\d{4}/");
  });

  it("predicate failure detail matches Python wording", () => {
    expect(Assertion.predicate(() => false).check("x")[1]).toBe("predicate returned False");
  });

  it("jsonSchema reports non-JSON replies", () => {
    const [ok, detail] = Assertion.jsonSchema({ required: ["id"] }).check("not json");
    expect(ok).toBe(false);
    expect(detail.startsWith("reply is not JSON:")).toBe(true);
  });

  it("jsonSchema fails required keys against non-object JSON", () => {
    const [ok, detail] = Assertion.jsonSchema({ required: ["id"] }).check("[1, 2]");
    expect(ok).toBe(false);
    expect(detail).toBe("missing required key 'id'");
  });

  it("jsonSchema enforces only `required` (Python parity — type is not checked)", () => {
    expect(Assertion.jsonSchema({ type: "object" }).check("[1, 2]")).toEqual([true, "matched"]);
  });

  it("assertion kinds use the Python wire spelling", () => {
    expect(Assertion.contains("x").kind).toBe("contains");
    expect(Assertion.regex("x").kind).toBe("regex");
    expect(Assertion.predicate(() => true).kind).toBe("predicate");
    expect(Assertion.jsonSchema({}).kind).toBe("json_schema");
  });
});

// --- Probe + Rubric ----------------------------------------------------------

describe("Probe", () => {
  it("supports inline assertion constructors", () => {
    const p = new Probe({
      exampleInput: "Book a table for 2 at 7pm",
      expect: Probe.contains("confirm"),
    });
    expect(p.expect.check("Confirmed!")[0]).toBe(true);
    expect(p.exampleInput.startsWith("Book")).toBe(true);
  });

  it("exposes all four assertion shortcuts", () => {
    expect(Probe.regex("\\d").kind).toBe("regex");
    expect(Probe.predicate(() => true).kind).toBe("predicate");
    expect(Probe.jsonSchema({}).kind).toBe("json_schema");
  });
});

describe("Rubric", () => {
  it("fails if any dimension is below threshold", () => {
    const r = new Rubric({
      dimensions: [
        new RubricDimension({ name: "relevance", criterion: "answers booking", threshold: 0.8 }),
        new RubricDimension({ name: "politeness", criterion: "is polite", threshold: 0.5 }),
      ],
    });
    expect(r.passes({ relevance: 0.9, politeness: 0.9 })).toBe(true);
    expect(r.passes({ relevance: 0.7, politeness: 0.9 })).toBe(false);
  });

  it("defaults threshold to 1.0 and missing scores to 0.0", () => {
    const r = new Rubric({
      dimensions: [new RubricDimension({ name: "quality", criterion: "is good" })],
    });
    expect(r.passes({ quality: 1.0 })).toBe(true);
    expect(r.passes({ quality: 0.99 })).toBe(false);
    expect(r.passes({})).toBe(false);
  });
});

// --- CapabilitySpec / Action state -------------------------------------------

describe("CapabilitySpec", () => {
  it("static state is UNVERIFIABLE without a probe, NOT_STARTED with one", () => {
    expect(new CapabilitySpec({ id: "x" }).state).toBe(CapabilityState.UNVERIFIABLE);
    expect(
      new CapabilitySpec({
        id: "x",
        probe: new Probe({ exampleInput: "hi", expect: Probe.contains("hi") }),
      }).state,
    ).toBe(CapabilityState.NOT_STARTED);
  });
});

describe("Action", () => {
  it("is CapabilitySpec-compatible (probe + state) and carries scopes", () => {
    const a = new Action({
      id: "book",
      behavior: "book a table",
      probe: new Probe({ exampleInput: "book for 2", expect: Probe.contains("confirm") }),
      scopes: ["calendar:write"],
    });
    expect(a.probe?.expect.check("confirmed")[0]).toBe(true);
    expect(a.state).toBe(CapabilityState.NOT_STARTED);
    expect(a.scopes).toEqual(["calendar:write"]);
  });

  it("without a probe is unverifiable", () => {
    expect(new Action({ id: "x" }).state).toBe(CapabilityState.UNVERIFIABLE);
  });

  it("has no price attribute (pricing removed)", () => {
    // Pricing is removed — Action must not carry a price field.
    expect("price" in new Action({ id: "x" })).toBe(false);
  });
});

// --- normalization -----------------------------------------------------------

describe("normalizeCapabilities", () => {
  it("mixes str, dict, and spec", () => {
    const [card, registry] = normalizeCapabilities([
      "menu",
      { id: "hours", name: "Hours" },
      new CapabilitySpec({
        id: "reservations",
        behavior: "book a table",
        probe: new Probe({ exampleInput: "book for 2", expect: Probe.contains("confirm") }),
      }),
    ]);
    expect(card).toEqual([
      { id: "menu", name: "Menu" },
      { id: "hours", name: "Hours" },
      { id: "reservations", name: "Reservations" },
    ]);
    expect(Object.keys(registry)).toEqual(["reservations"]);
    expect(registry["reservations"]?.probe?.expect.check("confirmed")[0]).toBe(true);
  });

  it("rejects a dict without id", () => {
    expect(() => normalizeCapabilities([{ name: "no id" }])).toThrow(/missing 'id'/);
  });

  it("rejects an invalid capability type", () => {
    expect(() => normalizeCapabilities([42 as never])).toThrow(TypeError);
  });

  it("title-cases string capabilities like Python str.title()", () => {
    const [card] = normalizeCapabilities(["reservations", "menu_catalog"]);
    expect(card).toEqual([
      { id: "reservations", name: "Reservations" },
      { id: "menu_catalog", name: "Menu Catalog" },
    ]);
  });

  it("returns empty card and registry for null/undefined/[] input", () => {
    expect(normalizeCapabilities(null)).toEqual([[], {}]);
    expect(normalizeCapabilities(undefined)).toEqual([[], {}]);
    expect(normalizeCapabilities([])).toEqual([[], {}]);
  });

  it("keeps dict name verbatim, titles a missing one, and drops non-card keys", () => {
    const [card] = normalizeCapabilities([
      { id: "x", name: "X", description: "thing" },
      { id: "table_service" },
      // Wire-Capability-shaped input: tags are NOT part of the normalized
      // card entry (Python drops them too).
      { id: "hours", description: "opening hours", tags: ["info"] },
    ]);
    expect(card).toEqual([
      { id: "x", name: "X", description: "thing" },
      { id: "table_service", name: "Table Service" },
      { id: "hours", name: "Hours", description: "opening hours" },
    ]);
  });

  it("omits empty-string descriptions from dict entries", () => {
    const [card] = normalizeCapabilities([{ id: "x", name: "X", description: "" }]);
    expect(card).toEqual([{ id: "x", name: "X" }]);
  });

  it("emits CapabilitySpec description onto the card, never behavior/probe", () => {
    const [card, registry] = normalizeCapabilities([
      new CapabilitySpec({
        id: "reservations",
        behavior: "book a table",
        description: "Books tables at the restaurant",
        probe: new Probe({ exampleInput: "book", expect: Probe.contains("ok") }),
      }),
    ]);
    expect(card).toEqual([
      {
        id: "reservations",
        name: "Reservations",
        description: "Books tables at the restaurant",
      },
    ]);
    expect(Object.keys(registry)).toEqual(["reservations"]);
  });

  it("registers a spec only when it carries behavior or a probe", () => {
    const [card, registry] = normalizeCapabilities([
      new CapabilitySpec({ id: "menu", description: "just card copy" }),
    ]);
    expect(card).toEqual([{ id: "menu", name: "Menu", description: "just card copy" }]);
    expect(registry).toEqual({});
  });

  // --- Action → card + registry (test_actions.py) ---------------------------

  it("Action emits scopes into card and registry", () => {
    const [card, registry] = normalizeCapabilities([
      new Action({
        id: "book",
        behavior: "book a table",
        probe: new Probe({ exampleInput: "book", expect: Probe.contains("ok") }),
        scopes: ["calendar:write"],
      }),
      "menu", // plain capability: no scopes
    ]);
    const book = card.find((c) => c.id === "book");
    expect(book?.scopes).toEqual(["calendar:write"]);
    expect(book && "behavior" in book).toBe(false);
    expect(book && "probe" in book).toBe(false);
    expect(book && "price" in book).toBe(false); // pricing removed — never on the card

    const menu = card.find((c) => c.id === "menu");
    expect(menu && "scopes" in menu).toBe(false);

    expect("book" in registry).toBe(true);
    expect(registry["book"]?.probe).not.toBeNull();
  });

  it("Action without scopes emits a clean card entry", () => {
    const [card] = normalizeCapabilities([
      new Action({
        id: "menu",
        behavior: "b",
        probe: new Probe({ exampleInput: "x", expect: Probe.contains("ok") }),
      }),
    ]);
    expect(card).toEqual([{ id: "menu", name: "Menu" }]); // no empty scopes/price keys
  });
});
