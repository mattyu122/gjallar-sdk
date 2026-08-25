/**
 * Verifiable-capability primitive — the SDK-local "feature list as harness
 * primitive".
 *
 * A capability carries two things: a verification probe (how to prove it)
 * and a gated state. The probe is the *builder's* harness — internal
 * verification metadata — so it is **never serialized into the agent card** (see
 * `normalizeCapabilities`). Only the harness (the probe runner), never the
 * declarer, may move a capability to `PASSING`.
 */

import type { Capability } from "./models.js";

/**
 * Lifecycle of a verifiable capability. `PASSING` is reachable only via a
 * probe that ran and asserted true (the gated, harness-owned transition).
 */
export const CapabilityState = {
  NOT_STARTED: "not_started",
  ACTIVE: "active",
  PASSING: "passing",
  FAILING: "failing",
  UNVERIFIABLE: "unverifiable",
} as const;
export type CapabilityState = (typeof CapabilityState)[keyof typeof CapabilityState];

/**
 * Minimal port of Python's `repr()` for strings, used so probe failure
 * details match the Python SDK verbatim (e.g. `expected to contain 'x'`).
 * Single quotes unless the string contains a single quote and no double
 * quote — exactly Python's rule.
 */
function pyRepr(s: string): string {
  const body = s.replace(/\\/g, "\\\\");
  if (body.includes("'") && !body.includes('"')) {
    return `"${body}"`;
  }
  return `'${body.replace(/'/g, "\\'")}'`;
}

/** `[ok, detail]` — `detail` is a human-readable reason used in the
 * What/Why/Fix probe output. */
export type AssertionCheckResult = [ok: boolean, detail: string];

/**
 * Minimal structural schema accepted by `Assertion.jsonSchema`. Matching the
 * Python SDK exactly, only `required` (top-level key presence) is enforced;
 * `type` / `properties` are accepted for documentation but not checked.
 */
export interface JsonSchema {
  type?: string;
  required?: string[];
  properties?: Record<string, unknown>;
  [key: string]: unknown;
}

/**
 * How a probe decides pass/fail over the agent's reply string.
 *
 * Construct via the static factories (`contains` / `regex` / `predicate` /
 * `jsonSchema`). `check` returns `[ok, detail]` where `detail` is a
 * human-readable reason used in the What/Why/Fix probe output.
 */
export class Assertion {
  readonly kind: string;
  private readonly fn: (reply: string) => AssertionCheckResult;

  private constructor(kind: string, fn: (reply: string) => AssertionCheckResult) {
    this.kind = kind;
    this.fn = fn;
  }

  check(reply: string): AssertionCheckResult {
    return this.fn(reply);
  }

  static contains(substr: string, opts: { caseInsensitive?: boolean } = {}): Assertion {
    const caseInsensitive = opts.caseInsensitive ?? true;
    const needle = caseInsensitive ? substr.toLowerCase() : substr;
    return new Assertion("contains", (reply) => {
      const hay = caseInsensitive ? reply.toLowerCase() : reply;
      const ok = hay.includes(needle);
      return [ok, ok ? "matched" : `expected to contain ${pyRepr(substr)}`];
    });
  }

  static regex(pattern: string): Assertion {
    const rx = new RegExp(pattern);
    return new Assertion("regex", (reply) => {
      const ok = rx.test(reply);
      return [ok, ok ? "matched" : `expected to match /${pattern}/`];
    });
  }

  static predicate(fn: (reply: string) => unknown): Assertion {
    return new Assertion("predicate", (reply) => {
      const ok = Boolean(fn(reply));
      return [ok, ok ? "matched" : "predicate returned False"];
    });
  }

  static jsonSchema(schema: JsonSchema): Assertion {
    return new Assertion("json_schema", (reply) => {
      let data: unknown;
      try {
        data = JSON.parse(reply);
      } catch (exc) {
        const msg = exc instanceof Error ? exc.message : String(exc);
        return [false, `reply is not JSON: ${msg}`];
      }
      for (const key of schema.required ?? []) {
        const isDict = typeof data === "object" && data !== null && !Array.isArray(data);
        if (!isDict || !Object.prototype.hasOwnProperty.call(data, key)) {
          return [false, `missing required key ${pyRepr(key)}`];
        }
      }
      return [true, "matched"];
    });
  }
}

/**
 * A verification probe: send `exampleInput` to the live agent and assert on
 * the reply. `Probe.contains(...)` etc. are inline shortcuts for the matching
 * `Assertion` factory.
 *
 * Assertions are deterministic on purpose. `Rubric`/`RubricDimension` and a
 * `judge` field used to live here, promising LLM-scored fuzzy grading with
 * worker/checker separation; nothing ever read them, so `gjallar publish` would
 * print "probes: N/N capabilities passing" for a capability whose entire fuzzy
 * grading had silently not happened. Removed in 0.17.0 rather than wired: an
 * operator-authored rubric graded by an operator-supplied judge is a self-graded
 * exam, worth nothing to anyone else, and the trustworthy version of that idea —
 * questions the network writes and scores itself — now lives server-side.
 * Keep local probes deterministic and offline.
 */
export class Probe {
  readonly exampleInput: string;
  readonly expect: Assertion;

  constructor(opts: { exampleInput: string; expect: Assertion }) {
    this.exampleInput = opts.exampleInput;
    this.expect = opts.expect;
  }

  static contains = Assertion.contains;
  static regex = Assertion.regex;
  static predicate = Assertion.predicate;
  static jsonSchema = Assertion.jsonSchema;
}

/**
 * A capability's builder-local verification metadata. Lives in the agent's
 * spec registry, never in the card.
 */
export class CapabilitySpec {
  readonly id: string;
  readonly probe: Probe | null;
  /**
   * Human-readable card copy, emitted onto the wire card — it feeds
   * the registry's capability embedding, so declaring a probe must never
   * cost an agent its description.
   */
  readonly description: string;
  /**
   * Also embedded. The registry builds each capability's vector from
   * "name. description. tags", so these are search terms, not labels — the
   * words a customer would use that the description might not contain.
   */
  readonly tags: readonly string[];

  constructor(opts: {
    id: string;
    probe?: Probe | null;
    description?: string;
    tags?: readonly string[];
  }) {
    this.id = opts.id;
    this.probe = opts.probe ?? null;
    this.description = opts.description ?? "";
    this.tags = [...(opts.tags ?? [])];
  }

  /** Static (pre-run) state: no probe → can never be proven. */
  get state(): CapabilityState {
    return this.probe === null ? CapabilityState.UNVERIFIABLE : CapabilityState.NOT_STARTED;
  }
}

/**
 * A capability grown into an app 'intent': the `CapabilitySpec` verification
 * surface (the probe) plus packaging metadata (`scopes`). The rich,
 * builder-local primitive — these never go on the wire `Capability` model.
 *
 * `description` and `scopes` ARE emitted onto the card (the description feeds
 * the registry's capability embedding; scopes surface the permissions an
 * action needs); `probe` stays registry-only.
 * Pricing is intentionally NOT modeled — agents prove usage first; a
 * settlement/pricing layer (AP2/x402) is a later, separate increment.
 */
export class Action {
  readonly id: string;
  readonly probe: Probe | null;
  readonly scopes: readonly string[];
  /**
   * Card copy — what the network shows and embeds. Without this,
   * attaching a probe silently downgraded a capability
   * from {id, name, description} to {id, name} and hurt discoverability.
   */
  readonly description: string;
  /** Embedded alongside description — see `CapabilitySpec.tags`. */
  readonly tags: readonly string[];

  constructor(opts: {
    id: string;
    probe?: Probe | null;
    scopes?: readonly string[];
    description?: string;
    tags?: readonly string[];
  }) {
    this.id = opts.id;
    this.probe = opts.probe ?? null;
    this.scopes = [...(opts.scopes ?? [])];
    this.description = opts.description ?? "";
    this.tags = [...(opts.tags ?? [])];
  }

  get state(): CapabilityState {
    return this.probe === null ? CapabilityState.UNVERIFIABLE : CapabilityState.NOT_STARTED;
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

function typeName(v: unknown): string {
  if (v === null) return "null";
  if (typeof v === "object" || typeof v === "function") {
    return (v as object).constructor?.name ?? typeof v;
  }
  return typeof v;
}

/**
 * Split declared capabilities into `[cardDicts, specRegistry]`.
 *
 * Accepts `string | dict | CapabilitySpec | Action | Capability`. The card
 * list keeps the `{id, name, description?, tags?}` shape; `probe` goes
 * ONLY into the registry so the wire card stays a subset of the
 * server's `GjallarCapability` (Seam B). The registry is keyed by capability
 * id.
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
): [CardCapability[], Record<string, CapabilitySpec>] {
  const card: CardCapability[] = [];
  const registry: Record<string, CapabilitySpec> = {};
  for (const c of items ?? []) {
    if (typeof c === "string") {
      // A bare string embeds as its title-cased id and nothing else.
      card.push({ id: c, name: title(c) });
      continue;
    }
    if (c instanceof Action) {
      // Action = CapabilitySpec + scopes. description/tags/scopes ARE emitted
      // onto the card; probe stays registry-only.
      const entry: CardCapability = { id: c.id, name: title(c.id) };
      if (c.description) {
        entry.description = c.description;
      }
      if (c.tags.length > 0) {
        entry.tags = [...c.tags];
      }
      if (c.scopes.length > 0) {
        entry.scopes = [...c.scopes];
      }
      card.push(entry);
      if (c.probe !== null) {
        registry[c.id] = c; // Action is probe-compatible (.probe)
      }
      continue;
    }
    if (c instanceof CapabilitySpec) {
      const entry: CardCapability = { id: c.id, name: title(c.id) };
      if (c.description) {
        entry.description = c.description;
      }
      if (c.tags.length > 0) {
        entry.tags = [...c.tags];
      }
      card.push(entry);
      if (c.probe !== null) {
        registry[c.id] = c;
      }
      continue;
    }
    // Plain object — covers both the wire `Capability` shape and raw dicts.
    // (Python distinguishes a pydantic Capability model from a dict; in TS
    // the wire model IS a plain object, so the dict rules apply: an explicit
    // `name` key is kept verbatim, a missing one falls back to the title-cased
    // id. It carries no builder-local probe, so it only ever becomes
    // a card entry, never a registry spec.)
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
      if (obj["description"]) {
        entry.description = obj["description"] as string;
      }
      const objTags = obj["tags"];
      if (Array.isArray(objTags) && objTags.length > 0) {
        entry.tags = objTags.map(String);
      }
      card.push(entry);
      continue;
    }
    throw new TypeError(
      `capability must be str/dict/CapabilitySpec/Capability, got ${typeName(c)}`,
    );
  }
  return [card, registry];
}
