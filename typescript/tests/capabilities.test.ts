/**
 * Capability-declaration tests — mirrors Python's tests/test_actions.py,
 * tests/test_action_card_metadata.py, and the capability-normalization parts
 * of tests/test_simple.py.
 *
 * The `CapabilityState`, `Assertion` and `Probe` suites that lived here until
 * 0.20.0 went with those classes. What they exercised — an operator's own exam
 * marked by the operator's own answer key — is not evidence for anyone else and
 * never left the machine that ran it.
 */

import { describe, expect, it } from "vitest";
import { Action, CapabilitySpec, normalizeCapabilities } from "../src/capabilities.js";

// --- declarations ------------------------------------------------------------

describe("CapabilitySpec", () => {
  it("carries the card copy the registry embeds", () => {
    const spec = new CapabilitySpec({
      id: "menu",
      description: "Today's menu.",
      tags: ["food"],
    });
    expect(spec.id).toBe("menu");
    expect(spec.description).toBe("Today's menu.");
    expect(spec.tags).toEqual(["food"]);
  });

  it("has no probe or state surface", () => {
    const spec = new CapabilitySpec({ id: "x" }) as unknown as Record<string, unknown>;
    expect("probe" in spec).toBe(false);
    expect("state" in spec).toBe(false);
  });
});

describe("Action", () => {
  it("carries card copy and scopes", () => {
    const a = new Action({
      id: "book",
      description: "Book a table and confirm it back.",
      tags: ["booking", "table"],
      scopes: ["calendar:write"],
    });
    expect(a.id).toBe("book");
    expect(a.description).toBe("Book a table and confirm it back.");
    expect(a.tags).toEqual(["booking", "table"]);
    expect(a.scopes).toEqual(["calendar:write"]);
  });

  it("has no price or probe attribute", () => {
    const a = new Action({ id: "x" }) as unknown as Record<string, unknown>;
    expect("price" in a).toBe(false); // pricing removed
    expect("probe" in a).toBe(false); // probes removed in 0.20.0
    expect("state" in a).toBe(false);
  });
});

// --- normalization -----------------------------------------------------------

describe("normalizeCapabilities", () => {
  it("mixes str, dict, and spec", () => {
    const card = normalizeCapabilities([
      "menu",
      { id: "hours", name: "Hours" },
      new CapabilitySpec({ id: "reservations" }),
    ]);
    expect(card).toEqual([
      { id: "menu", name: "Menu" },
      { id: "hours", name: "Hours" },
      { id: "reservations", name: "Reservations" },
    ]);
  });

  it("rejects a dict without id", () => {
    expect(() => normalizeCapabilities([{ name: "no id" }])).toThrow(/missing 'id'/);
  });

  it("rejects an invalid capability type", () => {
    expect(() => normalizeCapabilities([42 as never])).toThrow(TypeError);
  });

  it("title-cases string capabilities like Python str.title()", () => {
    const card = normalizeCapabilities(["reservations", "menu_catalog"]);
    expect(card).toEqual([
      { id: "reservations", name: "Reservations" },
      { id: "menu_catalog", name: "Menu Catalog" },
    ]);
  });

  it("returns an empty card for null/undefined/[] input", () => {
    expect(normalizeCapabilities(null)).toEqual([]);
    expect(normalizeCapabilities(undefined)).toEqual([]);
    expect(normalizeCapabilities([])).toEqual([]);
  });

  it("keeps dict name verbatim, titles a missing one, and carries tags through", () => {
    const card = normalizeCapabilities([
      { id: "x", name: "X", description: "thing" },
      { id: "table_service" },
      // Wire-Capability-shaped input. `tags` MUST survive: the registry
      // embeds each capability as "name. description. tags", so dropping
      // them silently costs the agent a third of its search signal. This
      // assertion asserted the opposite until 0.10, citing the matching
      // Python bug as justification.
      { id: "hours", description: "opening hours", tags: ["info"] },
    ]);
    expect(card).toEqual([
      { id: "x", name: "X", description: "thing" },
      { id: "table_service", name: "Table Service" },
      { id: "hours", name: "Hours", description: "opening hours", tags: ["info"] },
    ]);
  });

  it("carries tags onto the card from an Action and a CapabilitySpec", () => {
    const card = normalizeCapabilities([
      new Action({
        id: "reservations",
        description: "Book, change or cancel a table.",
        tags: ["restaurant", "booking"],
      }),
      new CapabilitySpec({ id: "menu", description: "Today's menu.", tags: ["food"] }),
    ]);
    expect(card).toEqual([
      {
        id: "reservations",
        name: "Reservations",
        description: "Book, change or cancel a table.",
        tags: ["restaurant", "booking"],
      },
      { id: "menu", name: "Menu", description: "Today's menu.", tags: ["food"] },
    ]);
  });

  it("omits tags entirely when none are declared", () => {
    const card = normalizeCapabilities([new Action({ id: "x", description: "d" })]);
    expect(card).toEqual([{ id: "x", name: "X", description: "d" }]);
  });

  it("omits empty-string descriptions from dict entries", () => {
    const card = normalizeCapabilities([{ id: "x", name: "X", description: "" }]);
    expect(card).toEqual([{ id: "x", name: "X" }]);
  });

  it("emits CapabilitySpec description onto the card", () => {
    const card = normalizeCapabilities([
      new CapabilitySpec({
        id: "reservations",
        description: "Books tables at the restaurant",
      }),
    ]);
    expect(card).toEqual([
      {
        id: "reservations",
        name: "Reservations",
        description: "Books tables at the restaurant",
      },
    ]);
  });

  // --- Action → card (test_actions.py) --------------------------------------

  it("Action emits scopes into the card", () => {
    const card = normalizeCapabilities([
      new Action({ id: "book", scopes: ["calendar:write"] }),
      "menu", // plain capability: no scopes
    ]);
    const book = card.find((c) => c.id === "book");
    expect(book?.scopes).toEqual(["calendar:write"]);
    expect(book && "probe" in book).toBe(false);
    expect(book && "price" in book).toBe(false); // pricing removed — never on the card

    const menu = card.find((c) => c.id === "menu");
    expect(menu && "scopes" in menu).toBe(false);
  });

  it("Action without scopes emits a clean card entry", () => {
    const card = normalizeCapabilities([new Action({ id: "menu" })]);
    expect(card).toEqual([{ id: "menu", name: "Menu" }]); // no empty scopes/price keys
  });
});
