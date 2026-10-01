/**
 * Capability declarations — what an agent SAYS it can do.
 *
 * A capability is the operator's own claim, in the operator's own words. The
 * network carries it to people looking for an agent, shows it on the agent's
 * card as a claim, and lets them decide. It is not a verified fact and this
 * module does not pretend otherwise.
 *
 * Removed in 0.20.0: `Probe`, `Assertion` and `CapabilityState` — an operator
 * wrote the question, wrote the answer key, and ran the exam on their own
 * machine. Nothing stopped `Probe.contains("")`. It never left the laptop
 * either: probes were stripped from the wire card, so the registry never saw a
 * single result. Meanwhile the gate cost real people real publishes — `gjallar
 * init` scaffolded no probes, so `publish` refused; an agent that correctly set
 * its public URL ran its signature gate in strict mode and 401'd its own
 * unsigned probes. A gate that blocks honest agents and passes dishonest ones
 * is worse than no gate.
 *
 * Enforcement moved to where it can mean something: the network calls agents
 * for real, and one that misbehaves is demoted off the network. Post-hoc, on
 * evidence the network gathered itself.
 *
 * Mirrors `gjallar/capabilities.py` — COORDINATION.md requires the two SDKs
 * ship the same surface.
 */

import type { Capability } from "./models.js";

/**
 * One declared capability: an id plus the card copy that describes it.
 */
export class CapabilitySpec {
  readonly id: string;
  /**
   * Human-readable card copy, emitted onto the wire card. It feeds the
   * registry's capability embedding — this is the sentence a person reads
   * when deciding whether to trust the claim, so it is the whole product.
   */
  readonly description: string;
  /**
   * Also embedded. The registry builds each capability's vector from
   * "name. description. tags", so these are search terms, not labels — the
   * words a customer would use that the description might not contain.
   */
  readonly tags: readonly string[];

  constructor(opts: { id: string; description?: string; tags?: readonly string[] }) {
    this.id = opts.id;
    this.description = opts.description ?? "";
    this.tags = [...(opts.tags ?? [])];
  }
}

/**
 * A capability declaration that also carries a `scopes` list.
 *
 * `description` and `tags` are the whole product here. The registry embeds
 * each capability as "name. description. tags", so those two are the entire
 * semantic signal this capability carries on the network.
 *
 * `scopes` DOES NOTHING TODAY. It is written onto the wire card and read by
 * nobody: the server's `GjallarCapability` declares no such field, the
 * registration path projects each capability down to its `id`, and no
 * registry, orchestrator or web surface reads the key. Setting a scope grants
 * no permission, checks no permission, and displays nothing to anyone deciding
 * whether to use the agent. Do not build against it.
 *
 * It was meant to be consumed. 0.15.0 shipped it behind an explicit Seam B
 * gate — `GjallarCapability` was to add the field first, and the CHANGELOG
 * entry says in as many words that the SDK change is "inert to the backend
 * until then". The server half never landed, and the SDK half shipped anyway,
 * so "until then" is still now. The Seam B contract check diffs the pydantic
 * `Capability` wire model, which has no `scopes`; this class is not that
 * model, so it never entered the diff and the divergence went unseen — the
 * same blind spot that hid the `tags` bug described in
 * `normalizeCapabilities`.
 *
 * The field stays declared only because removing it from a public class would
 * break callers; whether it is eventually deleted, given a server-side
 * consumer, or kept as a documented reservation is an open decision.
 *
 * Pricing is intentionally NOT modeled — a settlement/pricing layer
 * (AP2/x402) is a later, separate increment.
 */
export class Action {
  readonly id: string;
  readonly scopes: readonly string[];
  readonly description: string;
  readonly tags: readonly string[];

  constructor(opts: {
    id: string;
    scopes?: readonly string[];
    description?: string;
    tags?: readonly string[];
  }) {
    this.id = opts.id;
    this.scopes = [...(opts.scopes ?? [])];
    this.description = opts.description ?? "";
    this.tags = [...(opts.tags ?? [])];
  }
}

/**
 * A normalized card entry: the `{id, name, description?, scopes?}` shape that
 * goes on the wire card. Declared as a type alias (not an interface) so it is
 * assignable where generic card dicts are expected.
 */
export type CardCapability = {
  id: string;
  name: string;
  description?: string;
  /** Embedded alongside description — see `normalizeCapabilities`. */
  tags?: string[];
  /** Emitted, but consumed by nothing on the server — see `Action`. */
  scopes?: string[];
};

/** Anything the simple API accepts as a declared capability. */
export type CapabilityInput =
  | string
  | Capability
  | CapabilitySpec
  | Action
  | Record<string, unknown>;

/** Port of Python's `str.title()`: uppercase each cased letter that follows
 * an uncased character, lowercase the rest. */
function pyTitle(s: string): string {
  let out = "";
  let prevCased = false;
  for (const ch of s) {
    const isCased = ch.toLowerCase() !== ch.toUpperCase();
    if (isCased) {
      out += prevCased ? ch.toLowerCase() : ch.toUpperCase();
    } else {
      out += ch;
    }
    prevCased = isCased;
  }
  return out;
}

function title(capId: string): string {
  return pyTitle(capId.replaceAll("_", " "));
}

/**
 * A capability's tags as the card carries them: the string members of an
 * array, blank ones included; anything that is not an array is no tags.
 *
 * The registry builds each capability's embedding text with
 * `", ".join(tags)`, and one non-string there raises and silently drops every
 * per-capability embedding the agent has. Stringifying instead (until 0.31.0)
 * turned a stray `null` into the search term "null". Python's `_string_tags`
 * in `capabilities.py` is the same rule (it also takes a tuple, which JSON
 * cannot carry).
 */
function stringTags(tags: unknown): string[] {
  return Array.isArray(tags) ? tags.filter((t): t is string => typeof t === "string") : [];
}

/** Python truthiness, which Python's `if c.get("description")` tests: an
 * empty list or object is falsy there, though truthy in JavaScript. */
function pyTruthy(v: unknown): boolean {
  if (Array.isArray(v)) return v.length > 0;
  if (typeof v === "object" && v !== null) return Object.keys(v).length > 0;
  return Boolean(v);
}

function typeName(v: unknown): string {
  if (v === null) return "null";
  if (typeof v === "object" || typeof v === "function") {
    return (v as object).constructor?.name ?? typeof v;
  }
  return typeof v;
}

/**
 * Normalize declared capabilities into the wire card's shape.
 *
 * Accepts `string | dict | CapabilitySpec | Action | Capability` and returns
 * `{id, name, description?, tags?, scopes?}` entries. Everything but `scopes`
 * is a subset of the server's `GjallarCapability` (Seam B); `scopes` is not on
 * that model and is read by nothing on the server — see `Action` for why it is
 * emitted regardless.
 *
 * Returned a `[card, specRegistry]` pair until 0.20.0. The second element
 * existed only to hold probes back from the wire; with probes gone it was
 * always empty, so it is gone too.
 *
 * EVERY branch below must carry `description` and `tags` through when they are
 * present. The registry embeds each capability as "name. description. tags",
 * so a field dropped here is not a cosmetic loss — it is semantic signal the
 * capability never gets, and the agent goes unfound for requests it could have
 * served. `tags` was silently dropped in every branch until 0.19.0 even though
 * the wire model and the server schema both declared it, which is exactly the
 * kind of gap a structural field diff cannot catch.
 */
export function normalizeCapabilities(
  items?: readonly CapabilityInput[] | null,
): CardCapability[] {
  const card: CardCapability[] = [];
  for (const c of items ?? []) {
    if (typeof c === "string") {
      // A bare string embeds as its title-cased id and nothing else.
      card.push({ id: c, name: title(c) });
      continue;
    }
    if (c instanceof Action) {
      const entry: CardCapability = { id: c.id, name: title(c.id) };
      if (pyTruthy(c.description)) {
        entry.description = c.description;
      }
      const tags = stringTags(c.tags);
      if (tags.length > 0) {
        entry.tags = tags;
      }
      if (c.scopes.length > 0) {
        entry.scopes = [...c.scopes];
      }
      card.push(entry);
      continue;
    }
    if (c instanceof CapabilitySpec) {
      const entry: CardCapability = { id: c.id, name: title(c.id) };
      if (pyTruthy(c.description)) {
        entry.description = c.description;
      }
      const tags = stringTags(c.tags);
      if (tags.length > 0) {
        entry.tags = tags;
      }
      card.push(entry);
      continue;
    }
    // Plain object — covers both the wire `Capability` shape and raw dicts.
    // (Python distinguishes a pydantic Capability model from a dict; in TS
    // the wire model IS a plain object, so the dict rules apply: an explicit
    // `name` key is kept verbatim, a missing one falls back to the
    // title-cased id.)
    if (typeof c === "object" && c !== null && !Array.isArray(c)) {
      const obj = c as Record<string, unknown>;
      if (!("id" in obj)) {
        throw new Error(`capability dict missing 'id': ${JSON.stringify(obj)}`);
      }
      const id = obj["id"] as string;
      const entry: CardCapability = {
        id,
        name: "name" in obj ? (obj["name"] as string) : title(String(id)),
      };
      if (pyTruthy(obj["description"])) {
        entry.description = obj["description"] as string;
      }
      const tags = stringTags(obj["tags"]);
      if (tags.length > 0) {
        entry.tags = tags;
      }
      card.push(entry);
      continue;
    }
    throw new TypeError(
      `capability must be str/dict/CapabilitySpec/Capability, got ${typeName(c)}`,
    );
  }
  return card;
}
