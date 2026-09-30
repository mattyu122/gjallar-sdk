/**
 * What an agent needs before it can go on, said to Gjallar.
 *
 * A handler that cannot proceed without a detail — a city, a date, a yes or
 * no before it books — returns `needInput(...)` instead of a sentence. The
 * SDK ends the invocation as an A2A task in `input-required` carrying the
 * need, structured, under `metadata.gjallar.needs`. Gjallar then decides who
 * answers: it fills the need from a fact it holds for certain (the user's
 * time zone, an answer they gave to the same field earlier) and asks the
 * agent again on the same task, or it asks the user on the agent's behalf and
 * routes the answer back. The handler reads what came back from
 * `ctx.answers`.
 *
 * The need is addressed to the caller, never to the user: whether Gjallar
 * gets the answer from a person or from what it already knows is Gjallar's
 * business. So there is one primitive, and no way to talk to the user
 * directly.
 *
 * For a handler driven by a model with tools, `needInputTool()` is the same
 * primitive as a plain function the model can call; the SDK acts on it after
 * the handler returns, whatever the model wrote.
 *
 * Port of Python's `gjallar.needs` — every bound and every wire member is
 * identical (see DESIGN.md).
 */

import { AsyncLocalStorage } from "node:async_hooks";
import type { Answer } from "./models.js";
import { parseJsonWithinDepth } from "./pyjson.js";

export const MAX_NEEDS = 5;
export const MAX_QUESTION_CHARS = 200;
export const MAX_OPTIONS = 6;
export const MAX_OPTION_CHARS = 60;
export const KINDS = ["value", "choice", "confirm"] as const;
export const SOURCES = ["user_confirmed", "request", "prior_answer"] as const;

export type NeedKind = (typeof KINDS)[number];

const FIELD_RE = /^[a-z][a-z0-9_]{0,31}$/;
// eslint-disable-next-line no-control-regex
const CONTROL_RE = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁠-⁤⁦-⁩﻿]/g;

export interface NeedInit {
  kind?: NeedKind;
  options?: readonly string[];
  required?: boolean;
  allowFreeText?: boolean;
}

/**
 * One detail the agent cannot go on without.
 *
 * `field` is the agent's own name for it and the key the answer comes back
 * under. `kind` is `value` (any short text), `choice` (one of `options`; free
 * text still allowed unless `allowFreeText` is false) or `confirm` (a yes or
 * no, with exactly two `options` in the order `[affirmative, negative]`; the
 * user's "yes" maps to the first and "no" to the second, and Gjallar never
 * answers a confirm on the user's behalf).
 */
export class Need {
  readonly field: string;
  readonly question: string;
  readonly kind: NeedKind;
  readonly options: readonly string[];
  readonly required: boolean;
  readonly allowFreeText: boolean;

  constructor(field: string, question: string, init: NeedInit = {}) {
    if (!FIELD_RE.test(field)) {
      throw new Error(`needInput: field ${JSON.stringify(field)} must match ^[a-z][a-z0-9_]{0,31}$`);
    }
    const cleanQuestion = clean(question, MAX_QUESTION_CHARS);
    if (!cleanQuestion) throw new Error(`needInput: ${JSON.stringify(field)} needs a question`);
    const kind = init.kind ?? "value";
    if (!KINDS.includes(kind)) throw new Error(`needInput: kind ${JSON.stringify(kind)} is not one of ${KINDS.join(", ")}`);
    // Counted as given: an oversized list is refused before any of it is cleaned.
    const given = init.options ?? [];
    if (given.length > MAX_OPTIONS) throw new Error(`needInput: at most ${MAX_OPTIONS} options`);
    const options = given.map((o) => clean(o, MAX_OPTION_CHARS)).filter(Boolean);
    if (kind === "confirm" && options.length !== 2) {
      throw new Error("needInput: a confirm needs exactly two options, [affirmative, negative]");
    }
    this.field = field;
    this.question = cleanQuestion;
    this.kind = kind;
    this.options = Object.freeze(options);
    this.required = init.required ?? true;
    this.allowFreeText = init.allowFreeText ?? true;
    Object.freeze(this);
  }

  asDict(): Record<string, unknown> {
    return {
      field: this.field,
      question: this.question,
      kind: this.kind,
      options: [...this.options],
      required: this.required,
      allow_free_text: this.allowFreeText,
    };
  }
}

/**
 * What a handler returns to end its invocation asking for input.
 *
 * Immutable: `also(...)` returns a new one with a further need, so a handler
 * that is missing two details says so once:
 *
 *     return needInput("city", "Which city?").also("check_in", "Check-in date?");
 */
export class NeedInput {
  readonly needs: readonly Need[];

  constructor(needs: readonly Need[]) {
    if (needs.length === 0) throw new Error("needInput: at least one need");
    if (needs.length > MAX_NEEDS) throw new Error(`needInput: at most ${MAX_NEEDS} needs`);
    const fields = needs.map((n) => n.field);
    if (new Set(fields).size !== fields.length) throw new Error("needInput: each field once");
    this.needs = Object.freeze([...needs]);
    Object.freeze(this);
  }

  also(field: string, question: string, init: NeedInit = {}): NeedInput {
    return new NeedInput([...this.needs, new Need(field, question, init)]);
  }

  /** The first required need's question — what a plain client shows. */
  get question(): string {
    const required = this.needs.filter((n) => n.required);
    return (required[0] ?? this.needs[0]!).question;
  }

  asWire(): Record<string, unknown>[] {
    return this.needs.map((n) => n.asDict());
  }

  toString(): string {
    return this.question;
  }
}

/**
 * Return this from a handler to say what you need before you can go on.
 *
 * Validated here, so a malformed need fails in your tests rather than on the
 * wire: `field` is a slug, `question` one line of at most 200 characters, at
 * most 6 options of 60, a `confirm` exactly two.
 */
export function needInput(field: string, question: string, init: NeedInit = {}): NeedInput {
  return new NeedInput([new Need(field, question, init)]);
}

// -- what Gjallar sends back ------------------------------------------------

/**
 * `metadata.gjallar.answers` as `field -> Answer`, bounded; unknown or
 * malformed entries are dropped. Unsigned on the wire: the same answers are
 * rendered into the message text, which the invocation proof covers.
 */
export function parseAnswers(gjallarMeta: unknown): Record<string, Answer> {
  const raw = isRecord(gjallarMeta) ? gjallarMeta["answers"] : undefined;
  if (!isRecord(raw)) return {};
  const answers: Record<string, Answer> = {};
  for (const [key, entry] of Object.entries(raw).slice(0, MAX_NEEDS)) {
    if (!FIELD_RE.test(key) || !isRecord(entry)) continue;
    const value = clean(entry["value"], MAX_QUESTION_CHARS);
    const source = entry["source"];
    if (value && typeof source === "string" && (SOURCES as readonly string[]).includes(source)) {
      answers[key] = { value, source };
    }
  }
  return answers;
}

// -- the tool form ------------------------------------------------------------
// A model with tools calls a function; the handler's own return value is
// whatever the model then wrote. So the need is RECORDED when the tool is
// called and ACTED ON by the SDK after the handler returns — the same
// record-then-act pattern as the SDK's recall tool. The record lives in an
// AsyncLocalStorage the server opens around dispatch (the port of Python's
// ContextVar; `runWithNeedRecording` replaces the set/reset pair because ALS
// scopes are structured).

interface Recorded {
  needs: Need[];
}

const recording = new AsyncLocalStorage<Recorded>();

/** Internal: the server records the tool form's needs around a handler call. */
export function runWithNeedRecording<T>(fn: () => T): T {
  return recording.run({ needs: [] }, fn);
}

/** Internal: what the tool form recorded during this invocation, if anything. */
export function takeRecorded(): NeedInput | null {
  const current = recording.getStore();
  if (!current || current.needs.length === 0) return null;
  return new NeedInput(current.needs);
}

/**
 * The need as a plain function a model can call — schema from its parameters
 * and description, as LangChain, the Vercel AI SDK and Anthropic's tool runner
 * take it.
 *
 * Calling it records the need; the SDK ends the invocation asking for it once
 * the handler returns, whatever the model wrote after. Never throws inside a
 * handler: a malformed call returns the reason as text the model can act on.
 */
export function needInputTool(): (field: string, question: string, options?: string[]) => string {
  return function askForDetail(field: string, question: string, options?: string[]): string {
    const current = recording.getStore();
    if (!current) return "Not inside an invocation; ask in your reply instead.";
    let need: Need;
    try {
      need = needInputFromToolCall({ field, question, options: options ?? [] }).needs[0]!;
    } catch (e) {
      return e instanceof Error ? e.message : String(e);
    }
    // The first question for a field stands: a second call for the same field
    // would fail the "each field once" check when the needs are assembled,
    // after the model has already ended its turn.
    if (current.needs.some((n) => n.field === need.field)) {
      return "Recorded already; the first question for that detail stands.";
    }
    if (current.needs.length >= MAX_NEEDS) return `Recorded already; at most ${MAX_NEEDS} details per turn.`;
    current.needs = [...current.needs, need];
    return "Recorded. End your turn now; Gjallar will get the answer.";
  };
}

// -- the tool, defined once ---------------------------------------------------
// Name, description and schema are pinned byte-for-byte against the Python
// twin (src/gjallar/needs.py) by tests/test_tool_formats.py there.

export const NEED_INPUT_TOOL_NAME = "ask_for_detail";
export const NEED_INPUT_TOOL_DESCRIPTION =
  "Ask the customer, through Gjallar, for ONE detail you cannot go on " +
  "without — a city, a date, a yes or no before you act. Do NOT guess it and " +
  "do NOT ask in your reply text: call this, then end your turn. The answer " +
  "arrives with the next message. Do NOT call it for anything the customer " +
  "already said, or for details you can reasonably do without.";
export const NEED_INPUT_PARAMETERS_SCHEMA = {
  type: "object",
  properties: {
    field: {
      type: "string",
      description: "A short snake_case name for the detail, e.g. city, check_in, party_size.",
    },
    question: {
      type: "string",
      description: "What to ask the customer, in their language, one line.",
    },
    options: {
      type: "array",
      items: { type: "string" },
      description: "Up to six likely answers, shown as buttons. Omit when there are none.",
    },
  },
  required: ["field", "question"],
} as const;

/**
 * The need a model asked for through the tool. Throws for a malformed call,
 * with the reason in words the model can act on.
 */
export function needInputFromToolCall(args: unknown): NeedInput {
  let parsed: unknown = args;
  if (typeof args === "string") {
    try {
      parsed = parseJsonWithinDepth(args);
    } catch (e) {
      throw new Error(`${NEED_INPUT_TOOL_NAME}: arguments are not JSON (${e instanceof Error ? e.message : String(e)})`);
    }
  }
  if (!isRecord(parsed)) throw new Error(`${NEED_INPUT_TOOL_NAME}: arguments must be an object`);
  const rawOptions = parsed["options"];
  const options = Array.isArray(rawOptions) ? rawOptions.map((o) => String(o)) : [];
  return needInput(String(parsed["field"] ?? ""), String(parsed["question"] ?? ""), {
    kind: options.length ? "choice" : "value",
    options,
  });
}

/**
 * The needs a model asked for across several tool calls, or null. A
 * malformed call is skipped: the model's text then stands as the reply. A
 * field asked for twice keeps its first question. Past the fifth distinct
 * field the rest are dropped, as the tool form drops them: a model that asks
 * for six details must not turn the request into a 500.
 */
export function needsFromToolCalls(calls: Iterable<unknown>): NeedInput | null {
  const needs: Need[] = [];
  for (const args of calls) {
    let need: Need;
    try {
      need = needInputFromToolCall(args).needs[0]!;
    } catch {
      continue;
    }
    if (needs.length < MAX_NEEDS && needs.every((n) => n.field !== need.field)) needs.push(need);
  }
  return needs.length ? new NeedInput(needs) : null;
}

// -- the text protocol: any model, any framework, no tool wiring -------------
// A model that has no tool wired can still say what it needs: one line in its
// reply, a marker followed by the same JSON the tool takes. The harness
// (`autoNeeds: true`) appends the instruction to the customer's message and
// reads the marker out of the reply. Less exact than a real tool call — it
// depends on the model following the instruction — so it is off unless the
// operator turns it on, and scaffolded projects turn it on.

export const NEED_MARKER = "GJALLAR_NEED ";

export const INSTRUCTION_BLOCK =
  "[GJALLAR] If you cannot go on without a detail the customer has not " +
  "given, do not guess and do not ask in prose. Put this on a line of its " +
  "own, and nothing else on that line:\n" +
  'GJALLAR_NEED {"field": "<snake_case_name>", "question": "<what to ask, one line>", ' +
  '"options": ["<up to six likely answers, or omit>"]}\n' +
  "The customer will be asked, and their answer arrives with the next message. " +
  "Do not use this for anything the customer already said.";

/** The customer's message with the instruction after it. */
export function withInstruction(message: string): string {
  return `${message}\n\n${INSTRUCTION_BLOCK}`;
}

/**
 * The need a reply carries as marker lines, or null. Malformed marker lines
 * are ignored; a reply with no well-formed marker is plain text.
 */
export function parseMarked(reply: string): NeedInput | null {
  const lines = (reply ?? "").split(/\r?\n/).map((line) => line.trim());
  return needsFromToolCalls(
    lines.filter((line) => line.startsWith(NEED_MARKER)).map((line) => line.slice(NEED_MARKER.length)),
  );
}

function clean(value: unknown, limit: number): string {
  if (typeof value !== "string") return "";
  const joined = value.replace(CONTROL_RE, "").split(/\s+/).filter(Boolean).join(" ");
  // Cut by code point, as Python's slice does. Cut by UTF-16 unit, a question
  // ending in an emoji could end in half of it: a lone surrogate.
  return Array.from(joined).slice(0, limit).join("");
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
