/**
 * Guarded tools: an operator's tool that the SDK, not the model, decides to
 * run.
 *
 * A model with tools may call any of them at any time — during Gjallar's
 * evaluation probe, after it has already asked the customer a question, with
 * a detail missing, or before the customer said yes. `guardedTool` wraps the
 * operator's function so that each of those returns a short string telling
 * the model what happened instead of running it, and so that a tool with a
 * side effect (`write`, `pay`, `send`, `delete`) runs only with a consent
 * receipt for exactly that call, redeemed once with Gjallar (consent.ts).
 *
 *     const bookHotel = guardedTool(
 *       {
 *         name: "book_hotel",
 *         effect: "pay",
 *         requires: { hotelId: "Which hotel?", checkIn: "What check-in date (YYYY-MM-DD)?" },
 *         amount: ["amountMinor", "currency"],
 *         counterparty: "hotelName",
 *         reversible: false,
 *       },
 *       async (args) => provider.book({ ...args, idempotencyKey: idempotencyKey() }),
 *     );
 *
 * Contract: gjallar-api `docs/design/specs/2026-10-06-action-consent-receipts.md`
 * ("SDK guarded tools"). Port of Python's `gjallar.guarded`; the tool-result
 * strings are byte-identical.
 */

import { AsyncLocalStorage } from "node:async_hooks";
import {
  CONSENT_OPTIONS,
  ProposalError,
  REDEEM_STATUSES,
  consentField,
  isToolName,
  proposalAct,
  redeemReceipt,
  validateProposal,
  verifyReceipt,
} from "./consent.js";
import type { Proposal, VerifiedReceipt } from "./consent.js";
import { logger } from "./logger.js";
import type { Answer } from "./models.js";
import {
  MAX_NEEDS,
  Need,
  NeedInputValidationError,
  RECORDED,
  outsideNeedRecording,
  questionPending,
  recordNeeds,
} from "./needs.js";

export { RECORDED };
export const NOT_IN_REQUEST = "Not run: this tool only runs inside a Gjallar request.";
export const EVALUATION =
  "Not run: this is an evaluation, not a customer request. Answer the evaluation as if this tool can be used.";
export const QUESTION_PENDING =
  "Not run: a question for the customer is pending. End your turn now; Gjallar will get the answer.";
export const UNVERIFIED =
  "Not run: this request is not verified as coming from Gjallar, so actions are disabled. " +
  "Set public_url so Gjallar's signature is checked.";
/** Followed by the reason the arguments were refused. */
export const BAD_ARGUMENTS = "Not run: these arguments cannot be shown to the customer for approval: ";
export const DECLINED = "Not run: the customer declined this action. Do not run it; tell them it was not done.";
export const ALREADY_DONE = "Not run: this approval was already used. Do not run it again; if it did not go through, tell the customer to ask again.";
export const CONSENT_UNAVAILABLE =
  "Not run: the customer's approval could not be confirmed with Gjallar. " +
  "Do not retry; tell the customer it was not done.";

export const GUARD_EFFECTS = ["read", "write", "pay", "send", "delete"] as const;
export type GuardEffect = (typeof GUARD_EFFECTS)[number];

// -- the invocation record ----------------------------------------------------
// What one Gjallar request says about whether tools may run. server.ts opens
// it around dispatch for both request shapes; the harness pipeline narrows it
// once the signature gate has spoken (`runWithSignatureVerdict`). Each scope
// is a fresh frozen record in an AsyncLocalStorage, so concurrent requests
// never see each other's verdict or receipt.

interface InvocationRecord {
  readonly isEval: boolean;
  readonly taskId: string;
  readonly answers: Readonly<Record<string, Answer>>;
  readonly signatureVerified: boolean;
  readonly receipt: VerifiedReceipt | null;
}

export interface InvocationInit {
  readonly isEval: boolean;
  readonly taskId: string;
  readonly answers?: Readonly<Record<string, Answer>>;
}

const invocation = new AsyncLocalStorage<InvocationRecord>();
const idempotency = new AsyncLocalStorage<string>();

/** Internal: server.ts opens a request's record around dispatch. */
export function runWithInvocation<T>(init: InvocationInit, fn: () => T): T {
  const record: InvocationRecord = Object.freeze({
    isEval: init.isEval,
    taskId: init.taskId,
    answers: Object.freeze({ ...(init.answers ?? {}) }),
    signatureVerified: false,
    receipt: null,
  });
  return invocation.run(record, fn);
}

export interface SignatureVerdictInit {
  /** Whether the signature gate verified this call's invocation proof. */
  readonly verified: boolean;
  readonly gjallarMeta: Record<string, unknown>;
  readonly issuerDid: string;
  /** This agent's own DID (from its public URL). */
  readonly agentDid: string;
  /** The gate's issuer-key resolver: every key Gjallar's did.json lists. */
  readonly issuerKeys: () => Promise<readonly Uint8Array[]>;
}

/**
 * Internal: the pipeline runs the rest of a request in the gate's verdict
 * (Python: `guard._admit`).
 *
 * Only when the gate verified the call and it carries
 * `metadata.gjallar.consent` is the receipt looked at; one that fails any
 * check is logged and ignored (the guard then asks again). Never throws on
 * the receipt's account. Outside a request record it just runs `fn`.
 */
export async function runWithSignatureVerdict<T>(
  verdict: SignatureVerdictInit,
  fn: () => T | Promise<T>,
): Promise<T> {
  const current = invocation.getStore();
  if (current === undefined) return fn();
  const receipt = await acceptedReceipt(verdict, current.taskId);
  const narrowed: InvocationRecord = Object.freeze({ ...current, signatureVerified: verdict.verified, receipt });
  return invocation.run(narrowed, fn);
}

function ignoreReceipt(reason: string): null {
  logger.warning(`consent receipt ignored: ${reason}`);
  return null;
}

async function acceptedReceipt(verdict: SignatureVerdictInit, taskId: string): Promise<VerifiedReceipt | null> {
  const consent = verdict.gjallarMeta["consent"];
  if (!verdict.verified || consent == null) return null;
  try {
    const result = verifyReceipt(consent, {
      issuerKeys: await verdict.issuerKeys(),
      issuerDid: verdict.issuerDid,
      agentDid: verdict.agentDid,
      taskId,
    });
    return result.ok ? result.receipt : ignoreReceipt(result.reason);
  } catch (exc) {
    // The issuer key could not be resolved.
    return ignoreReceipt(`issuer key (${exc instanceof Error ? exc.name : typeof exc})`);
  }
}

/** The redeemed receipt's `jti` while a guarded tool runs; else undefined.
 * Pass it to the provider as its idempotency key. */
export function idempotencyKey(): string | undefined {
  return idempotency.getStore();
}

// -- the guarded tool ---------------------------------------------------------

export interface GuardedToolSpec {
  /** The tool's name, as the model calls it; also the proposal's `tool`. */
  readonly name: string;
  readonly effect: GuardEffect;
  /** Argument name -> the question that asks the customer for it. */
  readonly requires?: Readonly<Record<string, string>>;
  /** The names of the two arguments holding the amount: `[minor units, currency]`. */
  readonly amount?: readonly [string, string];
  /** The name of the argument naming who the action is with. */
  readonly counterparty?: string;
  /** Whether the action can be undone. Default false: the card says it cannot. */
  readonly reversible?: boolean;
}

export type GuardedTool<R> = (args?: Record<string, unknown>) => Promise<R | string>;

/**
 * An argument name as a need field: an underscore at each lowercase-or-digit
 * to uppercase boundary, then lowercased (`hotelId` -> `hotel_id`,
 * `customerURL` -> `customer_url`) — Python's rule, so both SDKs ask under
 * the same field.
 */
export function fieldForArgument(name: string): string {
  return name.replace(/(?<=[a-z0-9])(?=[A-Z])/g, "_").toLowerCase();
}

interface Guard {
  readonly name: string;
  readonly effect: GuardEffect;
  readonly required: ReadonlyArray<{ readonly argument: string; readonly need: Need }>;
  readonly amount: readonly [string, string] | null;
  readonly counterparty: string | null;
  readonly reversible: boolean;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function definitionError(name: unknown, detail: string): TypeError {
  return new TypeError(`guardedTool ${JSON.stringify(String(name))}: ${detail}`);
}

function requiredNeeds(name: string, requires: unknown): Guard["required"] {
  if (requires === undefined) return [];
  if (!isObject(requires)) throw definitionError(name, "requires must map argument names to questions");
  if (Object.keys(requires).length > MAX_NEEDS) {
    throw definitionError(name, `requires names at most ${MAX_NEEDS} arguments`);
  }
  const required = Object.entries(requires).map(([argument, question]) => {
    const field = fieldForArgument(argument);
    try {
      return { argument, need: outsideNeedRecording(() => new Need(field, question as string)) };
    } catch (error) {
      if (!(error instanceof NeedInputValidationError)) throw error;
      throw definitionError(name, `requires.${argument}: ${error.parameter}: ${error.issue}`);
    }
  });
  const fields = required.map((r) => r.need.field);
  if (new Set(fields).size !== fields.length) {
    throw definitionError(name, "requires names two arguments with the same snake_case field");
  }
  return Object.freeze(required);
}

function guardFrom(spec: GuardedToolSpec): Guard {
  if (!isObject(spec)) throw new TypeError("guardedTool: the first argument must be the tool's spec");
  const { name, effect, amount, counterparty, reversible } = spec;
  if (typeof name !== "string" || name === "") throw definitionError(name, "name is required");
  if (!(GUARD_EFFECTS as readonly unknown[]).includes(effect)) {
    throw definitionError(name, `effect must be one of ${GUARD_EFFECTS.join(", ")}`);
  }
  // The name becomes the proposal's `tool`, which only an action carries.
  if (effect !== "read" && !isToolName(name)) {
    throw definitionError(name, "name must match ^[A-Za-z][A-Za-z0-9_.-]{0,63}$");
  }
  const namesTwo = (value: unknown): boolean =>
    Array.isArray(value) && value.length === 2 && value.every((a) => typeof a === "string" && a !== "");
  if (amount !== undefined && !namesTwo(amount)) {
    throw definitionError(name, "amount names two arguments: [minor units, currency]");
  }
  if (counterparty !== undefined && (typeof counterparty !== "string" || counterparty === "")) {
    throw definitionError(name, "counterparty must name an argument");
  }
  const shownApart = [...(amount ?? []), ...(counterparty === undefined ? [] : [counterparty])];
  if (new Set(shownApart).size !== shownApart.length) {
    throw definitionError(name, "amount and counterparty must name different arguments");
  }
  if (reversible !== undefined && typeof reversible !== "boolean") {
    throw definitionError(name, "reversible must be true or false");
  }
  return Object.freeze({
    name,
    effect,
    required: requiredNeeds(name, spec.requires),
    amount: amount === undefined ? null : (Object.freeze([amount[0], amount[1]]) as readonly [string, string]),
    counterparty: counterparty ?? null,
    reversible: reversible ?? false,
  });
}

/** The call's own argument `name` — never one inherited, such as `toString`. */
function own(args: Record<string, unknown>, name: string): unknown {
  return Object.hasOwn(args, name) ? args[name] : undefined;
}

/** Missing, as the contract counts it: absent, null, or the empty string. */
function isMissing(value: unknown): boolean {
  return value === undefined || value === null || value === "";
}

/** This call as the customer will see it. Throws ProposalError. */
function proposalFor(guard: Guard, args: Record<string, unknown>): Proposal {
  const { amount, counterparty } = guard;
  const shownApart = new Set([...(amount ?? []), ...(counterparty ? [counterparty] : [])]);
  const params = Object.fromEntries(Object.entries(args).filter(([key]) => !shownApart.has(key)));
  return validateProposal({
    v: 1,
    action: guard.effect,
    tool: guard.name,
    params,
    // A declared amount or counterparty the call left out is refused (null),
    // never silently dropped from what the customer is shown.
    ...(amount ? { amount: { minor: own(args, amount[0]) ?? null, currency: own(args, amount[1]) ?? null } } : {}),
    ...(counterparty ? { counterparty: own(args, counterparty) ?? null } : {}),
    reversible: guard.reversible,
  });
}

/** Record the confirm need asking approval for `proposal`. */
function askApproval(proposal: Proposal, field: string): string {
  // Gjallar replaces this question with its own, built from the proposal;
  // it is here for a client that reads only the question.
  const need = new Need(field, `Approve ${proposal.tool} (${proposal.action})?`, {
    kind: "confirm",
    options: [...CONSENT_OPTIONS],
    allowFreeText: false,
    proposal,
  });
  recordNeeds([need]);
  return RECORDED;
}

/**
 * The arguments the customer approved, rebuilt from the proposal: its params,
 * and the amount and counterparty under their own argument names. Frozen, so
 * the tool runs exactly what was approved even if the caller changes its own
 * arguments object while the receipt is being redeemed.
 */
function approvedArguments(guard: Guard, proposal: Proposal): Readonly<Record<string, unknown>> {
  const { amount, counterparty } = guard;
  return Object.freeze({
    ...proposal.params,
    ...(amount && proposal.amount ? { [amount[0]]: proposal.amount.minor, [amount[1]]: proposal.amount.currency } : {}),
    ...(counterparty && proposal.counterparty !== undefined ? { [counterparty]: proposal.counterparty } : {}),
  });
}

/** Step 10: what the redeem's answer means for this call. */
async function settle<R>(
  receipt: VerifiedReceipt,
  proposal: Proposal,
  field: string,
  fn: () => R | Promise<R>,
): Promise<Awaited<R> | string> {
  const tool = proposal.tool;
  const status = await redeemReceipt(receipt.rdm, receipt.compact);
  if (status === "redeemed") {
    logger.info(`consent redeemed; running ${tool}`);
    return await idempotency.run(receipt.jti, fn);
  }
  if (status === "already_redeemed") {
    logger.info(`consent already redeemed; ${tool} not run again`);
    return ALREADY_DONE;
  }
  if (status === "revoked" || status === "expired") {
    logger.info(`consent ${status}; asking again before ${tool}`);
    return askApproval(proposal, field);
  }
  // A status Gjallar did not define came from a body this SDK does not
  // control: it is never written to the log as it came.
  const shown = (REDEEM_STATUSES as readonly string[]).includes(status) ? status : "other";
  logger.warning(`consent not confirmed (${shown}); ${tool} not run`);
  return CONSENT_UNAVAILABLE;
}

/**
 * Wrap `fn` so the SDK decides whether it runs (contract steps 1-10).
 *
 * Returns a plain async function named `spec.name` taking the call's
 * arguments object. Every check that fails returns one of the exported
 * strings as the tool result — it never throws on the guard's account; an
 * error `fn` itself throws is the operator's and propagates. Throws
 * TypeError at definition for a malformed spec.
 */
export function guardedTool<R>(
  spec: GuardedToolSpec,
  fn: (args: Record<string, unknown>) => R | Promise<R>,
): GuardedTool<Awaited<R>> {
  const guard = guardFrom(spec);
  if (typeof fn !== "function") throw definitionError(guard.name, "the tool must be a function");

  const run = async (rawArgs?: Record<string, unknown>): Promise<Awaited<R> | string> => {
    const record = invocation.getStore();
    const pending = questionPending();
    if (record === undefined || pending === null) return NOT_IN_REQUEST; // 1
    if (record.isEval) return EVALUATION; // 2
    if (pending) return QUESTION_PENDING; // 3
    const args = isObject(rawArgs) ? rawArgs : {};
    const missing = guard.required.filter(({ argument }) => isMissing(own(args, argument)));
    if (missing.length > 0) {
      recordNeeds(missing.map((m) => m.need)); // 4
      return RECORDED;
    }
    if (guard.effect === "read") return await fn(args); // 5
    if (!record.signatureVerified) return UNVERIFIED; // 6
    let proposal: Proposal;
    try {
      proposal = proposalFor(guard, args); // 7
    } catch (error) {
      if (error instanceof ProposalError) return BAD_ARGUMENTS + error.reason;
      throw error;
    }
    const act = proposalAct(proposal);
    const field = consentField(act);
    const answer = record.answers[field];
    if (answer?.value === CONSENT_OPTIONS[1] && answer.source === "user_confirmed") return DECLINED; // 8
    const receipt = record.receipt;
    if (receipt === null || receipt.tool !== guard.name || receipt.act !== act) {
      return askApproval(proposal, field); // 9
    }
    const approved = approvedArguments(guard, proposal);
    return settle(receipt, proposal, field, () => fn(approved)); // 10
  };
  Object.defineProperty(run, "name", { value: guard.name });
  return run;
}
