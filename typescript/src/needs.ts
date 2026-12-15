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
import { ProposalError, consentField, proposalAct, proposalForWire, validateProposal } from "./consent.js";
import type { Proposal } from "./consent.js";
import { pyLstrip, pySplitLines, pyStrip } from "./evaluation.js";
import type { Answer } from "./models.js";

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

export const MAX_ARGUMENT_BYTES = 16384;
export const MAX_ARGUMENT_DEPTH = 16;

const ERROR_PARAMETERS = new Set(["arguments", "field", "question", "options", "kind", "required", "allow_free_text", "proposal", "needs", "multiple"]);
const ERROR_ISSUES = new Set(["string_required", "nonblank_required", "too_long", "single_line_required", "array_required", "too_many", "distinct_required", "invalid_format", "invalid_kind", "boolean_required", "value_requires_empty", "choice_requires_options", "confirm_requires_two", "nonempty_array_required", "need_required", "too_large", "invalid_json", "too_deep", "duplicate_key", "object_required", "unknown_parameter", "required", "invalid_value", "confirm_required", "field_mismatch", "choice_required"]);

export class NeedInputValidationError extends Error {
  readonly reason = "invalid_need_input";
  readonly code = "invalid_need_input";
  readonly parameter: string;
  readonly issue: string;
  constructor(parameter: string, issue: string) {
    const safeParameter = ERROR_PARAMETERS.has(parameter) ? parameter : "arguments";
    const safeIssue = ERROR_ISSUES.has(issue) ? issue : "invalid_value";
    super(`ask_for_detail: ${safeParameter}: ${safeIssue}. Correct the arguments and retry.`);
    this.parameter = safeParameter;
    this.issue = safeIssue;
    this.name = "NeedInputValidationError";
  }
  asDict(): Record<string, string> {
    return { reason: this.reason, code: this.code, parameter: this.parameter, issue: this.issue };
  }
}

function invalid(parameter: string, issue: string): never {
  const error = new NeedInputValidationError(parameter, issue);
  const current = recording.getStore();
  if (current) {
    current.sequence += 1;
    current.error = error;
  }
  throw error;
}

function strictText(value: unknown, parameter: string, limit: number): string {
  if (typeof value !== "string") return invalid(parameter, "string_required");
  if (Array.from(value).length > limit) return invalid(parameter, "too_long");
  // No normalization: hidden controls and unpaired surrogates are invalid.
  const points = Array.from(value);
  if (points.some((c) => {
    const point = c.codePointAt(0)!;
    return point < 32 || point === 127 || (point >= 0xd800 && point <= 0xdfff) ||
      point === 0x85 || point === 0x2028 || point === 0x2029 || /[​-‏‪-‮⁠-⁤⁦-⁩﻿]/u.test(c);
  })) return invalid(parameter, "single_line_required");
  const whitespace = " \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000";
  if (points.every((point) => whitespace.includes(point))) return invalid(parameter, "nonblank_required");
  return value;
}

function strictOptions(value: unknown): readonly string[] {
  if (!Array.isArray(value)) return invalid("options", "array_required");
  if (value.length > MAX_OPTIONS) return invalid("options", "too_many");
  const options = Array.from(value, (item) => strictText(item, "options", MAX_OPTION_CHARS));
  if (new Set(options).size !== options.length) return invalid("options", "distinct_required");
  return options;
}

export interface NeedInit {
  kind?: NeedKind;
  options?: readonly string[];
  required?: boolean;
  allowFreeText?: boolean;
  /**
   * The action this confirm asks approval for (consent.ts). Only with
   * `kind: "confirm"`, and `field` must be the one its hash derives
   * (`consentField(proposalAct(proposal))`). Guarded tools build these.
   */
  proposal?: Proposal | Record<string, unknown> | null;
  /**
   * The customer may pick several of the options. Only with `kind: "choice"`;
   * the answer then carries every pick (`answerValuesFor(ctx, field)`).
   */
  multiple?: boolean;
}

const NEED_INIT_KEYS = ["kind", "options", "required", "allowFreeText", "proposal", "multiple"];

/**
 * One detail the agent cannot go on without.
 *
 * `field` is the agent's own name for it and the key the answer comes back
 * under. `kind` is `value` (any short text), `choice` (one of `options`; free
 * text still allowed unless `allowFreeText` is false) or `confirm` (a yes or
 * no, with exactly two `options` in the order `[affirmative, negative]`; the
 * user's "yes" maps to the first and "no" to the second, and Gjallar never
 * answers a confirm on the user's behalf). A confirm may carry a `proposal`:
 * Gjallar then shows the customer a card built from it, and a tap on Approve
 * comes back with a signed consent receipt (see consent.ts and guard.ts).
 *
 * `multiple` lets the customer pick several of a `choice`'s options; the
 * answer then carries every pick. Only on a `choice`, so never on a confirm
 * or with a proposal. A Gjallar that predates it asks a single choice, and the
 * picks are then that one answer.
 */
export class Need {
  readonly field: string;
  readonly question: string;
  readonly kind: NeedKind;
  readonly options: readonly string[];
  readonly required: boolean;
  readonly allowFreeText: boolean;
  readonly multiple: boolean;
  readonly proposal?: Proposal;

  constructor(field: string, question: string, init: NeedInit = {}) {
    if (typeof field !== "string" || !FIELD_RE.test(field) || field.includes("\n")) {
      invalid("field", "invalid_format");
    }
    strictText(question, "question", MAX_QUESTION_CHARS);
    if (!isRecord(init) || Object.keys(init).some((key) => !NEED_INIT_KEYS.includes(key))) {
      invalid("arguments", "unknown_parameter");
    }
    const kind = init.kind === undefined ? "value" : init.kind;
    if (typeof kind !== "string" || !(KINDS as readonly string[]).includes(kind)) invalid("kind", "invalid_kind");
    const required = init.required === undefined ? true : init.required;
    const allowFreeText = init.allowFreeText === undefined ? true : init.allowFreeText;
    if (typeof required !== "boolean") invalid("required", "boolean_required");
    if (typeof allowFreeText !== "boolean") invalid("allow_free_text", "boolean_required");
    const multiple = init.multiple === undefined ? false : init.multiple;
    if (typeof multiple !== "boolean") invalid("multiple", "boolean_required");
    const options = strictOptions(init.options === undefined ? [] : init.options);
    if (kind === "value" && options.length) invalid("options", "value_requires_empty");
    if (kind === "choice" && !options.length) invalid("options", "choice_requires_options");
    if (kind === "confirm" && options.length !== 2) invalid("options", "confirm_requires_two");
    if (multiple && kind !== "choice") invalid("multiple", "choice_required");
    const proposal = init.proposal == null ? undefined : confirmProposal(field, kind as NeedKind, init.proposal);
    this.field = field;
    this.question = question;
    this.kind = kind as NeedKind;
    this.options = Object.freeze([...options]);
    this.required = required;
    this.allowFreeText = allowFreeText;
    this.multiple = multiple;
    if (proposal !== undefined) this.proposal = proposal;
    Object.freeze(this);
  }

  asDict(): Record<string, unknown> {
    const wire = {
      field: this.field,
      question: this.question,
      kind: this.kind,
      options: [...this.options],
      required: this.required,
      allow_free_text: this.allowFreeText,
      // Present only when set, so a single pick is on the wire as before.
      ...(this.multiple ? { multiple: true } : {}),
    };
    // Present only when set, so a need without one is on the wire as before.
    return this.proposal === undefined ? wire : { ...wire, proposal: proposalForWire(this.proposal) };
  }
}

/** A confirm's proposal, validated, under the field its hash derives. */
function confirmProposal(field: string, kind: NeedKind, value: unknown): Proposal {
  if (kind !== "confirm") invalid("proposal", "confirm_required");
  let proposal: Proposal;
  try {
    proposal = validateProposal(value);
  } catch (error) {
    if (error instanceof ProposalError) invalid("proposal", "invalid_value");
    throw error;
  }
  if (field !== consentField(proposalAct(proposal))) invalid("proposal", "field_mismatch");
  return proposal;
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
    if (!Array.isArray(needs) || needs.length === 0) invalid("needs", "nonempty_array_required");
    if (needs.length > MAX_NEEDS) invalid("needs", "too_many");
    if (Array.from(needs).some((need) => !(need instanceof Need))) invalid("needs", "need_required");
    const fields = needs.map((n) => n.field);
    if (new Set(fields).size !== fields.length) invalid("needs", "distinct_required");
    this.needs = Object.freeze([...needs]);
    const current = recording.getStore();
    if (current) validationStamps.set(this, [current, current.sequence]);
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
      answers[key] = { value, values: picks(entry["values"], value), source };
    }
  }
  return answers;
}

/**
 * The options picked for a multi-choice need: `values` when it is a list of
 * strings, each cleaned like `value`, blanks dropped, at most one per option.
 * Otherwise `value` is the one pick, which is also what an older Gjallar's
 * answer to a multi-choice need is.
 */
function picks(raw: unknown, value: string): readonly string[] {
  if (Array.isArray(raw) && raw.every((item) => typeof item === "string")) {
    const found: string[] = [];
    for (const item of raw as string[]) {
      if (found.length >= MAX_OPTIONS) break;
      const pick = clean(item, MAX_OPTION_CHARS);
      if (pick) found.push(pick);
    }
    if (found.length) return Object.freeze(found);
  }
  return Object.freeze([value]);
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
  error: NeedInputValidationError | null;
  sequence: number;
}

const recording = new AsyncLocalStorage<Recorded>();
const validationStamps = new WeakMap<NeedInput, readonly [Recorded, number]>();

/** Internal: the server records the tool form's needs around a handler call. */
export function runWithNeedRecording<T>(fn: () => T): T {
  return recording.run({ needs: [], error: null, sequence: 0 }, fn);
}

/**
 * Internal: whether a question is already pending in this invocation — a
 * need recorded, or an `ask_for_detail` call refused and not yet repaired
 * (the turn fails on it unless the model fixes it). `null` outside one.
 */
export function questionPending(): boolean | null {
  const current = recording.getStore();
  if (!current) return null;
  return current.needs.length > 0 || current.error !== null;
}

/**
 * Internal: record needs raised in code (guarded tools) beside the tool
 * form's, so the pipeline ends the invocation asking for them. A field
 * already recorded keeps its first question, and the record never grows past
 * MAX_NEEDS (Python `guard._record`). False outside an invocation.
 */
export function recordNeeds(needs: readonly Need[]): boolean {
  const current = recording.getStore();
  if (!current) return false;
  const asked = new Set(current.needs.map((n) => n.field));
  const fresh: Need[] = [];
  for (const need of needs) {
    if (asked.has(need.field)) continue;
    asked.add(need.field);
    fresh.push(need);
  }
  current.needs = [...current.needs, ...fresh].slice(0, MAX_NEEDS);
  return true;
}

/** Internal: run `fn` outside any invocation's recording, so a validation
 * failure in it cannot fail the invocation (used at tool definition). */
export function outsideNeedRecording<T>(fn: () => T): T {
  return recording.exit(fn);
}

/** Internal: what the tool form recorded during this invocation, if anything. */
export function takeRecorded(): NeedInput | null {
  const current = recording.getStore();
  if (current?.error) throw current.error;
  if (!current || current.needs.length === 0) return null;
  return new NeedInput(current.needs);
}

/** Internal: only a freshly validated returned need repairs pending failure. */
export function clearRecordedError(reply: NeedInput): boolean {
  const current = recording.getStore();
  const stamp = validationStamps.get(reply);
  if (!current?.error || !stamp || stamp[0] !== current || stamp[1] < current.sequence) return false;
  current.error = null;
  current.needs = [];
  return true;
}

/** What a tool that recorded a need answers the model — pinned with Python. */
export const RECORDED = "Recorded. End your turn now; Gjallar will get the answer.";

/**
 * The need as a plain function a model can call — schema from its parameters
 * and description, as LangChain, the Vercel AI SDK and Anthropic's tool runner
 * take it.
 *
 * Calling it records the need; the SDK ends the invocation asking for it once
 * the handler returns, whatever the model wrote after. Never throws inside a
 * handler: a malformed call returns the reason as text the model can act on.
 */
export function needInputTool(): (field: string, question: string, options?: string[] | null, multiple?: boolean | null) => string {
  return function askForDetail(field: string, question: string, options?: string[] | null, multiple?: boolean | null): string {
    const current = recording.getStore();
    if (!current) return "Not inside an invocation; ask in your reply instead.";
    let need: Need;
    try {
      if (arguments.length > 4) invalid("arguments", "unknown_parameter");
      need = needInputFromToolCall({
        field, question, options: options == null ? [] : options, ...(multiple == null ? {} : { multiple }),
      }).needs[0]!;
    } catch (e) {
      return JSON.stringify({ error: e instanceof NeedInputValidationError ? e.asDict() : new NeedInputValidationError("arguments", "invalid_value").asDict(), fix: "Correct the arguments and retry." });
    }
    // The first question for a field stands: a second call for the same field
    // would fail the "each field once" check when the needs are assembled,
    // after the model has already ended its turn.
    if (current.needs.some((n) => n.field === need.field)) {
      current.error = null;
      return "Recorded already; the first question for that detail stands.";
    }
    if (current.needs.length >= MAX_NEEDS) {
      try { invalid("needs", "too_many"); }
      catch (error) { return JSON.stringify({ error: (error as NeedInputValidationError).asDict(), fix: "Correct the arguments and retry." }); }
    }
    current.needs = [...current.needs, need];
    current.error = null;
    return RECORDED;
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
      minLength: 1, maxLength: 32, pattern: "^[a-z][a-z0-9_]{0,31}$",
      description: "A short snake_case name for the detail, e.g. city, check_in, party_size.",
    },
    question: {
      type: "string",
      minLength: 1, maxLength: 200,
      description: "What to ask the customer, in their language, one line.",
    },
    options: {
      type: "array",
      items: { type: "string", minLength: 1, maxLength: 60 },
      maxItems: 6, uniqueItems: true,
      description: "Up to six likely answers, shown as buttons. Omit when there are none.",
    },
    multiple: {
      type: "boolean",
      description: "true when the customer may pick several of the options, e.g. which days suit them. Only with options. Omit for one pick.",
    },
  },
  required: ["field", "question"],
  additionalProperties: false,
} as const;

/** Decode bounded JSON, refusing duplicate keys before accepting any value. */
function decodeArguments(text: string): unknown {
  if (Array.from(text).some((char) => { const point = char.codePointAt(0)!; return point >= 0xd800 && point <= 0xdfff; })) invalid("arguments", "invalid_json");
  if (Buffer.byteLength(text, "utf8") > MAX_ARGUMENT_BYTES) invalid("arguments", "too_large");
  const stack: (Set<string> | null)[] = [];
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];
    if (char === '"') {
      const start = i;
      let escaped = false;
      i += 1;
      for (; i < text.length; i += 1) {
        if (escaped) { escaped = false; continue; }
        if (text[i] === "\\") { escaped = true; continue; }
        if (text[i] === '"') break;
      }
      let after = i + 1;
      while (after < text.length && /\s/.test(text[after]!)) after += 1;
      if (text[after] === ":") {
        let key: unknown;
        try { key = JSON.parse(text.slice(start, i + 1)); }
        catch { invalid("arguments", "invalid_json"); }
        const keys = stack[stack.length - 1];
        if (keys && typeof key === "string") {
          if (keys.has(key)) invalid("arguments", "duplicate_key");
          keys.add(key);
        }
      }
    } else if (char === "{" || char === "[") {
      stack.push(char === "{" ? new Set<string>() : null);
      if (stack.length > MAX_ARGUMENT_DEPTH) invalid("arguments", "too_deep");
    } else if (char === "}" || char === "]") stack.pop();
  }
  try {
    return JSON.parse(text, (_key, value: unknown) => {
      if (typeof value === "number" && !Number.isFinite(value)) invalid("arguments", "invalid_json");
      return value;
    });
  } catch (error) {
    if (error instanceof NeedInputValidationError) throw error;
    return invalid("arguments", "invalid_json");
  }
}

/** Strict arguments; rejected calls remain pending until explicitly repaired. */
export function needInputFromToolCall(args: unknown): NeedInput {
  const parsed: unknown = typeof args === "string" ? decodeArguments(args) : args;
  if (!isRecord(parsed)) return invalid("arguments", "object_required");
  if (Object.keys(parsed).some((key) => !["field", "question", "options", "multiple"].includes(key))) invalid("arguments", "unknown_parameter");
  if (!Object.hasOwn(parsed, "field")) invalid("field", "required");
  if (!Object.hasOwn(parsed, "question")) invalid("question", "required");
  const options = Object.hasOwn(parsed, "options") ? strictOptions(parsed["options"]) : [];
  return needInput(parsed["field"] as string, parsed["question"] as string, {
    kind: options.length ? "choice" : "value", options,
    ...(Object.hasOwn(parsed, "multiple") ? { multiple: parsed["multiple"] as boolean } : {}),
  });
}

/** Validate the entire batch; keep the first valid question per field. */
export function needsFromToolCalls(calls: Iterable<unknown>): NeedInput | null {
  const needs: Need[] = [];
  for (const args of calls) {
    const need = needInputFromToolCall(args).needs[0]!;
    if (needs.every((n) => n.field !== need.field)) {
      if (needs.length >= MAX_NEEDS) invalid("needs", "too_many");
      needs.push(need);
    }
  }
  return needs.length ? new NeedInput(needs) : null;
}

// -- the text protocol: any model, any framework, no tool wiring -------------
// A model that has no tool wired can still say what it needs: one line in its
// reply, a marker followed by the same JSON the tool takes. The harness
// (`autoNeeds: true`) appends the instruction to the customer's message and
// reads the marker out of the reply. Less exact than a real tool call — it
// depends on the model following the instruction. Simple entrypoints enable
// it by default, also with a harness that leaves it unset; an explicit
// false, as the option or on the harness, is respected.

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
 * `reply` without the instruction block this SDK appended to the message.
 *
 * An agent that echoes its input would otherwise hand the block's example line
 * back as its own request, and show the block to the customer. Only the exact
 * block goes, so a marker the model wrote is still read strictly.
 */
export function withoutInstruction(reply: string): string {
  return reply.split(`\n\n${INSTRUCTION_BLOCK}`).join("").split(INSTRUCTION_BLOCK).join("");
}

/**
 * Parse explicit markers strictly; ordinary replies contain no needs.
 */
export function parseMarked(reply: string): NeedInput | null {
  // The lines Python cuts and the whitespace Python strips, so both SDKs read
  // the same markers.
  const lines = pySplitLines(reply ?? "").map(pyStrip);
  return needsFromToolCalls(
    lines.filter((line) => line === "GJALLAR_NEED" || line.startsWith(NEED_MARKER))
      .map((line) => pyLstrip(line.slice("GJALLAR_NEED".length))),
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
