/**
 * The A2A discovery card — Gjallar Card Profile v1. Port of the Python SDK's
 * `a2a_card.py`; both SDKs emit the same bytes for the same config, key order
 * included (`../tests/fixtures/a2a_card_hotel.json` pins it).
 *
 * `/.well-known/gjallar.json` is a Gjallar-only schema: no standard A2A client
 * can discover an agent from it. This module projects the same card onto a
 * standard A2A 1.0 `AgentCard`, served at `/.well-known/agent-card.json`, so
 * the official `a2a-sdk` card resolver finds the agent too. It is derived from
 * `getCard()`, never from the config directly, so the two cards cannot
 * disagree about the invoke URL.
 *
 * AgentCard has no free-form member: a strict parser refuses an unknown
 * top-level field, and the official resolver drops unknown fields before it
 * checks a signature. The Gjallar fields a standard card lacks therefore ride
 * in the one slot A2A leaves to vendors, a `capabilities.extensions[]` entry
 * with its own URI.
 *
 * Deliberately NOT carried: `languages`, `pricing_model`, `sla`, capability
 * `scopes` and the `gjallar` version key. Nothing in the registry, the web app
 * or the orchestrator reads any of them; they come back when something does.
 */

import type { AgentCard } from "./agent.js";
import { normalizeCapabilities } from "./capabilities.js";
import type { CapabilityInput } from "./capabilities.js";
import { pyStrip } from "./evaluation.js";

/** The Gjallar extension's URI. Its version is in the path: a breaking
 * change gets a new URI, never a new meaning for this one. */
export const CARD_EXTENSION_URI = "https://gjallarai.com/a2a-ext/card/v1";

/** Where A2A 1.0 clients look for an agent's card. */
export const A2A_CARD_PATH = "/.well-known/agent-card.json";

const EXTENSION_DESCRIPTION = "Gjallar registry metadata";
const DEFAULT_VERSION = "1.0.0";
const TEXT_PLAIN = "text/plain";
const JSONRPC_BINDING = "JSONRPC";
const A2A_PROTOCOL_VERSION = "1.0";

/** One way to reach the agent: JSON-RPC, A2A 1.0, at the card's invoke URL. */
export type A2AInterface = { url: string; protocolBinding: string; protocolVersion: string };
export type A2AProvider = { organization: string; url: string };
export type A2ASkill = { id: string; name: string; description: string; tags: string[] };

/** The extension's params. Every member is optional and none is ever empty. */
export type GjallarCardParams = {
  agentId?: string;
  industry?: string;
  location?: Record<string, unknown>;
  tags?: string[];
};

export type A2AExtension = {
  uri: string;
  description: string;
  /** Always false: `true` makes every A2A client send an `A2A-Extensions`
   * header or get -32008 on every call — the clients this card exists for. */
  required: boolean;
  params: GjallarCardParams;
};

/** A standard A2A 1.0 AgentCard, in the order this module emits it. */
export type A2ACard = {
  name: string;
  description: string;
  supportedInterfaces: A2AInterface[];
  provider?: A2AProvider;
  version: string;
  capabilities: { streaming: boolean; pushNotifications: boolean; extensions: A2AExtension[] };
  defaultInputModes: string[];
  defaultOutputModes: string[];
  skills: A2ASkill[];
};

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Python truthiness — what `a or b` tests in the Python twin. An empty list
 * or object is falsy there, though truthy in JavaScript. */
function pyTruthy(v: unknown): boolean {
  if (Array.isArray(v)) return v.length > 0;
  if (isObject(v)) return Object.keys(v).length > 0;
  return Boolean(v);
}

/** Python's `a or b`. */
function pyOr<T>(a: unknown, b: T): T {
  return pyTruthy(a) ? (a as T) : b;
}

/** What the official SDK strips before canonicalising a card for its
 * signature: a value it strips must never be emitted, or a signed card would
 * not verify. */
function isEmptyValue(v: unknown): boolean {
  if (v === null || v === undefined || v === "") return true;
  return typeof v === "object" && !pyTruthy(v); // [] or {}
}

/** A string holding something besides whitespace — Python's whitespace, as
 * `str.strip()` reads it, not JavaScript's `trim()`. */
function isText(v: unknown): v is string {
  return typeof v === "string" && pyStrip(v) !== "";
}

/** A capability entry with an id the card can carry: a string holding text,
 * or an object (a plain one, a CapabilitySpec or an Action) whose `id` holds
 * text. */
function hasUsableId(entry: unknown): boolean {
  if (typeof entry === "string") return isText(entry);
  return isObject(entry) && isText(entry["id"]);
}

function nonEmptyStrings(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((t): t is string => typeof t === "string" && t !== "") : [];
}

/** The card's industry, stripped, or "" when it holds no text. */
function industryOf(card: Record<string, unknown>): string {
  const industry = card["industry"];
  return isText(industry) ? pyStrip(industry) : "";
}

/** A new object holding the location's filled members, or null when none is
 * left. Nested values are the operator's own, as they are in Python. */
function locationOf(card: Record<string, unknown>): Record<string, unknown> | null {
  const location = card["location"];
  if (!isObject(location)) return null;
  const kept = Object.fromEntries(Object.entries(location).filter(([, v]) => !isEmptyValue(v)));
  return Object.keys(kept).length > 0 ? kept : null;
}

function paramsOf(card: Record<string, unknown>): GjallarCardParams {
  const params: GjallarCardParams = {};
  const industry = industryOf(card);
  const agentId = card["agent_id"];
  if (typeof agentId === "string" && agentId !== "") params.agentId = agentId;
  if (industry) params.industry = industry;
  const location = locationOf(card);
  if (location !== null) params.location = location;
  const tags = nonEmptyStrings(card["tags"]);
  if (tags.length > 0) params.tags = tags;
  return params;
}

/** A2A requires both members of a provider, and the SDK has no source for a
 * url unless the operator gave one, so `getCard`'s default
 * `{organization: name}` is not carried. */
function providerOf(card: Record<string, unknown>): A2AProvider | null {
  const provider = card["provider"];
  if (!isObject(provider)) return null;
  const url = provider["url"];
  if (!isText(url)) return null;
  return { organization: pyOr(provider["organization"], card["name"] as string), url };
}

/**
 * One skill per declared capability. A2A requires each skill's description
 * and tags, which a capability may lack, so they get deterministic fallbacks:
 * the description is the skill's name, the tags its id.
 *
 * No capabilities means no skills — never a skill describing the agent. The
 * registry reads either of an agent's cards into ONE record, and a
 * gjallar.json with no capabilities fails its capabilities check; an invented
 * skill would let the same agent in through this card with a capability it
 * never declared. `skills: []` is incomplete to A2A too, which
 * `a2aCardProblems` reports and `gjallar verify` WARNs about.
 *
 * The capabilities are normalized again: a GjallarAgent built by hand may
 * hold entries that never went through `buildAgent`'s normalizer. Before
 * that, every entry with no usable id is skipped, as the registry skips it:
 * the normalizer throws on one (the route answered 500), and an id that is
 * not text makes a card the official parser refuses.
 */
function skillsOf(card: Record<string, unknown>): A2ASkill[] {
  const declared = card["capabilities"];
  const usable = Array.isArray(declared) ? declared.filter(hasUsableId) : [];
  const capabilities = normalizeCapabilities(usable as CapabilityInput[]);
  return capabilities.map((c) => {
    const name = pyOr(c.name, c.id);
    const tags = nonEmptyStrings(c.tags);
    return {
      id: c.id,
      name,
      description: pyOr(c.description, name),
      tags: tags.length > 0 ? tags : [c.id],
    };
  });
}

/**
 * The A2A 1.0 AgentCard for a gjallar.json card. Pure: `card` is exactly what
 * `GjallarAgent.getCard()` returns, and neither it nor anything it holds is
 * changed.
 */
export function buildA2ACard(card: AgentCard): A2ACard {
  const source = card as unknown as Record<string, unknown>;
  const provider = providerOf(source);
  return {
    name: card.name,
    description: card.description,
    supportedInterfaces: [
      {
        url: card.endpoints.invoke,
        protocolBinding: JSONRPC_BINDING,
        protocolVersion: A2A_PROTOCOL_VERSION,
      },
    ],
    ...(provider !== null ? { provider } : {}),
    version: pyOr(card.version, DEFAULT_VERSION),
    capabilities: {
      streaming: false,
      pushNotifications: false,
      extensions: [
        {
          uri: CARD_EXTENSION_URI,
          description: EXTENSION_DESCRIPTION,
          required: false,
          params: paramsOf(source),
        },
      ],
    },
    defaultInputModes: [TEXT_PLAIN],
    defaultOutputModes: [TEXT_PLAIN],
    skills: skillsOf(source),
  };
}

// ---------------------------------------------------------------------------
// Validation — what `gjallar verify` reports about a fetched card.
// ---------------------------------------------------------------------------

function isNonEmptyList(v: unknown): v is unknown[] {
  return Array.isArray(v) && v.length > 0;
}

/** JSON-RPC, A2A 1.x: the only way Gjallar calls an agent. */
function callableByGjallar(iface: unknown): boolean {
  if (!isObject(iface)) return false;
  const version = iface["protocolVersion"];
  return (
    iface["protocolBinding"] === JSONRPC_BINDING &&
    typeof version === "string" &&
    version.startsWith("1.")
  );
}

/** One line per member of an entry that holds no text, or one saying the
 * entry is not an object at all. */
function entryProblems(label: string, entry: unknown, members: readonly string[]): string[] {
  if (!isObject(entry)) return [`${label} is not an object`];
  return members.filter((m) => !isText(entry[m])).map((m) => `${label} has no ${m}`);
}

function interfaceProblems(interfaces: unknown): string[] {
  if (!isNonEmptyList(interfaces)) return ["supportedInterfaces is missing or empty"];
  const problems = interfaces.flatMap((iface, i) =>
    entryProblems(`supportedInterfaces[${i}]`, iface, ["url", "protocolBinding", "protocolVersion"]),
  );
  if (!interfaces.some(callableByGjallar)) {
    problems.push(
      "supportedInterfaces has no JSONRPC 1.x entry, the only way Gjallar calls an agent",
    );
  }
  return problems;
}

function skillProblems(skills: unknown): string[] {
  if (!isNonEmptyList(skills)) return ["skills is missing or empty"];
  return skills.flatMap((skill, i) => {
    const label = `skills[${i}]`;
    const problems = entryProblems(label, skill, ["id", "name", "description"]);
    if (!isObject(skill)) return problems;
    const tags = skill["tags"];
    if (!Array.isArray(tags) || !tags.some(isText)) problems.push(`${label} has no tags`);
    return problems;
  });
}

function providerProblems(provider: unknown): string[] {
  // An absent provider is fine (A2A makes it optional); JSON null reads as
  // absent, as it does to the official parser.
  if (provider === undefined || provider === null) return [];
  if (isObject(provider) && isText(provider["organization"]) && isText(provider["url"])) return [];
  return ["provider needs both an organization and a url"];
}

/**
 * Every A2A 1.0 REQUIRED member `card` is missing or has left empty, one
 * human-readable problem per entry, always in the same order — `gjallar
 * verify` prints the first. The official a2a-sdk parser does not enforce
 * REQUIRED members, so a card it parses can still be one no client can use;
 * this is our own check. Empty when none were found. Pure. The wording is
 * Python's `a2a_card_problems`, word for word.
 */
export function a2aCardProblems(card: unknown): string[] {
  if (!isObject(card)) return ["the card is not a JSON object"];
  const problems: string[] = [];
  for (const member of ["name", "description", "version"]) {
    if (!isText(card[member])) problems.push(`${member} is missing or empty`);
  }
  problems.push(...interfaceProblems(card["supportedInterfaces"]));
  if (!isObject(card["capabilities"])) problems.push("capabilities is not an object");
  for (const member of ["defaultInputModes", "defaultOutputModes"]) {
    if (!isNonEmptyList(card[member])) problems.push(`${member} is missing or empty`);
  }
  problems.push(...skillProblems(card["skills"]));
  problems.push(...providerProblems(card["provider"]));
  return problems;
}
