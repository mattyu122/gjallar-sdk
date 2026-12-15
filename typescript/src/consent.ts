/**
 * Consent receipts: what an agent asks the customer to approve, and Gjallar's
 * signed, single-use proof that they did.
 *
 * A guarded tool (guard.ts) that would act on the customer's behalf describes
 * the exact call as a *proposal*. Gjallar renders the approval card from the
 * proposal itself, never from the agent's wording, and when the customer taps
 * Approve it signs a *receipt* bound to this agent, this task and the
 * proposal's hash (`act`). The receipt arrives once, under
 * `metadata.gjallar.consent`; the agent redeems it with Gjallar before it
 * acts, so it can be used once.
 *
 * Contract: gjallar-api `docs/design/specs/2026-10-06-action-consent-receipts.md`.
 * Port of Python's `gjallar.consent` — every bound, hash and claim check is
 * identical, pinned by the shared vector `tests/vectors/consent_receipt.json`.
 */

import { createHash, createPublicKey, verify as cryptoVerify } from "node:crypto";
import { logger } from "./logger.js";
import { jcsCanonical } from "./signing.js";

export const PROPOSAL_VERSION = 1;
export const PROPOSAL_ACTIONS = ["write", "pay", "send", "delete"] as const;
export const MAX_PROPOSAL_PARAMS = 12;
export const MAX_PROPOSAL_STRING_CHARS = 200;
export const MAX_PROPOSAL_LIST_ITEMS = 10;
export const MAX_COUNTERPARTY_CHARS = 80;
export const MAX_PROPOSAL_BYTES = 4096;
/** The two options of every approval, in the order `[affirmative, negative]`. */
export const CONSENT_OPTIONS = ["Approve", "Decline"] as const;
export const CONSENT_RECEIPT_TYPE = "gjallar-consent/v1";
/** How far in the future a receipt's `iat` may be, for clock skew. */
export const RECEIPT_CLOCK_SKEW_S = 60;
export const REDEEM_TIMEOUT_MS = 5000;
/** The most of a redeem answer read; a larger one is not Gjallar's. */
export const MAX_REDEEM_BODY_BYTES = 4096;

export type ProposalAction = (typeof PROPOSAL_ACTIONS)[number];
export type ProposalScalar = string | number | boolean | null;
export type ProposalValue = ProposalScalar | readonly ProposalScalar[];

/** One action, exactly as the customer is asked to approve it. */
export interface Proposal {
  readonly v: 1;
  readonly action: ProposalAction;
  readonly tool: string;
  readonly params: Readonly<Record<string, ProposalValue>>;
  readonly amount?: { readonly minor: number; readonly currency: string };
  readonly counterparty?: string;
  readonly reversible: boolean;
}

const TOOL_RE = /^[A-Za-z][A-Za-z0-9_.-]{0,63}$/;
const PARAM_KEY_RE = /^[A-Za-z][A-Za-z0-9_]{0,31}$/;
const CURRENCY_RE = /^[A-Z]{3}$/;
const ACT_RE = /^sha256:[0-9a-f]{64}$/;
// What no string shown to the customer may hold: control characters (Cc),
// format characters such as bidi overrides and zero-width or tag characters
// (Cf), line and paragraph separators (Zl, Zp) and lone surrogates (Cs). The
// same rule as Python, the api and the web.
const HIDDEN_CHARACTER_RE = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u;
const LONE_SURROGATE_RE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/;
const REQUIRED_KEYS = ["v", "action", "tool", "params", "reversible"] as const;
const PROPOSAL_KEYS: ReadonlySet<string> = new Set([...REQUIRED_KEYS, "amount", "counterparty"]);

/** Whether `name` may name a guarded tool (a proposal's `tool`). */
export function isToolName(name: unknown): name is string {
  return typeof name === "string" && TOOL_RE.test(name);
}

/** A proposal outside the rules; `reason` names the rule, never a value.
 * The reasons are Python's `gjallar.consent` reasons, word for word. */
export class ProposalError extends Error {
  readonly reason: string;
  constructor(reason: string) {
    super(reason);
    this.name = "ProposalError";
    this.reason = reason;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value) as unknown;
  return proto === Object.prototype || proto === null;
}

/** Own members whose value is not `undefined` — what JSON would carry. */
function present(record: Record<string, unknown>): Array<[string, unknown]> {
  return Object.entries(record).filter(([, value]) => value !== undefined);
}

function isSafeInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value);
}

/** Whether `text` is more than `limit` code points (Python's `len`). */
function longerThan(text: string, limit: number): boolean {
  // A code point is at most two UTF-16 units: a cheap answer for the long ones.
  if (text.length > 2 * limit) return true;
  return text.length > limit && Array.from(text).length > limit;
}

function hasHiddenCharacter(text: string): boolean {
  return HIDDEN_CHARACTER_RE.test(text) || LONE_SURROGATE_RE.test(text);
}

const HIDDEN_CHARACTER = "a string with a control or invisible character";

function typeName(value: unknown): string {
  if (typeof value !== "object" || value === null) return typeof value;
  return (value as { constructor?: { name?: string } }).constructor?.name || "object";
}

/** A string, a safe integer, a boolean or null (Python `_check_scalar`). */
function scalar(value: unknown, where: string): ProposalScalar {
  if (value === null || typeof value === "boolean") return value;
  if (typeof value === "number") {
    // JavaScript has one number type: an integral value is an int, any other
    // (NaN and the infinities included) is what Python reads as a float.
    if (!Number.isInteger(value)) throw new ProposalError(`${where}: floats are not allowed`);
    if (!Number.isSafeInteger(value)) {
      throw new ProposalError(
        `${where}: integers must be between -${Number.MAX_SAFE_INTEGER} and ${Number.MAX_SAFE_INTEGER}`,
      );
    }
    return value;
  }
  if (typeof value === "string") {
    if (longerThan(value, MAX_PROPOSAL_STRING_CHARS)) {
      throw new ProposalError(`${where}: strings are at most ${MAX_PROPOSAL_STRING_CHARS} characters`);
    }
    if (hasHiddenCharacter(value)) throw new ProposalError(`${where}: ${HIDDEN_CHARACTER}`);
    return value;
  }
  if (Array.isArray(value) || isRecord(value)) {
    throw new ProposalError(`${where}: nested objects and lists are not allowed`);
  }
  throw new ProposalError(`${where}: ${typeName(value)} values are not allowed`);
}

function paramValue(value: unknown, where: string): ProposalValue {
  if (!Array.isArray(value)) return scalar(value, where);
  if (value.length > MAX_PROPOSAL_LIST_ITEMS) {
    throw new ProposalError(`${where}: lists hold at most ${MAX_PROPOSAL_LIST_ITEMS} items`);
  }
  // Array.from visits holes, so a sparse list is refused rather than skipped.
  return Object.freeze(Array.from(value, (item: unknown) => scalar(item, where)));
}

function validParams(value: unknown): Readonly<Record<string, ProposalValue>> {
  if (!isRecord(value)) throw new ProposalError("params must be an object");
  const entries = present(value);
  if (entries.length > MAX_PROPOSAL_PARAMS) {
    throw new ProposalError(`params: at most ${MAX_PROPOSAL_PARAMS} keys`);
  }
  const params: Record<string, ProposalValue> = {};
  for (const [key, v] of entries) {
    if (!PARAM_KEY_RE.test(key)) throw new ProposalError("params: keys must match ^[A-Za-z][A-Za-z0-9_]{0,31}$");
    params[key] = paramValue(v, `params.${key}`);
  }
  return Object.freeze(params);
}

function validAmount(value: unknown): { readonly minor: number; readonly currency: string } {
  const keys = isRecord(value) ? present(value).map(([key]) => key).sort() : [];
  if (!isRecord(value) || keys.join(",") !== "currency,minor") {
    throw new ProposalError("amount must be an object with exactly minor and currency");
  }
  const { minor, currency } = value;
  if (!isSafeInteger(minor) || minor < 0) {
    throw new ProposalError(`amount.minor: an integer from 0 to ${Number.MAX_SAFE_INTEGER}`);
  }
  if (typeof currency !== "string" || !CURRENCY_RE.test(currency)) {
    throw new ProposalError("amount.currency: three capital letters (ISO 4217)");
  }
  return Object.freeze({ minor, currency });
}

function validCounterparty(value: unknown): string {
  if (typeof value !== "string" || value.length === 0 || longerThan(value, MAX_COUNTERPARTY_CHARS)) {
    throw new ProposalError(`counterparty must be a string of 1 to ${MAX_COUNTERPARTY_CHARS} characters`);
  }
  if (hasHiddenCharacter(value)) throw new ProposalError(`counterparty: ${HIDDEN_CHARACTER}`);
  return value;
}

/**
 * Check `value` against the proposal rules and return a frozen copy.
 *
 * The checks run in Python's order and fail with its reasons. A member whose
 * value is `undefined` counts as absent, as JSON would drop it; a `null`
 * `amount` or `counterparty` is refused (absent means omitted, never null).
 */
export function validateProposal(value: unknown): Proposal {
  if (!isRecord(value)) throw new ProposalError("the proposal must be an object");
  const given = new Map(present(value));
  for (const key of REQUIRED_KEYS) {
    if (!given.has(key)) throw new ProposalError(`missing ${key}`);
  }
  if ([...given.keys()].some((key) => !PROPOSAL_KEYS.has(key))) {
    throw new ProposalError("unknown keys are not allowed");
  }
  if (given.get("v") !== PROPOSAL_VERSION) throw new ProposalError(`v must be ${PROPOSAL_VERSION}`);
  const action = given.get("action");
  if (typeof action !== "string" || !(PROPOSAL_ACTIONS as readonly string[]).includes(action)) {
    throw new ProposalError(`action must be one of ${PROPOSAL_ACTIONS.join(", ")}`);
  }
  const tool = given.get("tool");
  if (!isToolName(tool)) throw new ProposalError("tool must match ^[A-Za-z][A-Za-z0-9_.-]{0,63}$");
  const params = validParams(given.get("params"));
  const amount = given.has("amount") ? validAmount(given.get("amount")) : undefined;
  const counterparty = given.has("counterparty") ? validCounterparty(given.get("counterparty")) : undefined;
  const reversible = given.get("reversible");
  if (typeof reversible !== "boolean") throw new ProposalError("reversible must be true or false");
  const proposal: Proposal = Object.freeze({
    v: PROPOSAL_VERSION,
    action: action as ProposalAction,
    tool,
    params,
    ...(amount === undefined ? {} : { amount }),
    ...(counterparty === undefined ? {} : { counterparty }),
    reversible,
  });
  if (canonicalBytes(proposal).length > MAX_PROPOSAL_BYTES) {
    throw new ProposalError(`the proposal is over ${MAX_PROPOSAL_BYTES} bytes in canonical form`);
  }
  return proposal;
}

function canonicalBytes(proposal: Proposal): Buffer {
  return jcsCanonical(proposal as unknown as Record<string, unknown>);
}

/**
 * The proposal's canonical form: Python's `json.dumps(sort_keys=True,
 * separators=(",", ":"), ensure_ascii=True, allow_nan=False)`, as ASCII.
 * Validates first, so it never hashes something the rules refuse.
 */
export function proposalCanonical(proposal: unknown): string {
  return canonicalBytes(validateProposal(proposal)).toString("ascii");
}

/** `"sha256:" + hex(sha256(canonical(proposal)))` — what a receipt binds. */
export function proposalAct(proposal: unknown): string {
  return "sha256:" + createHash("sha256").update(proposalCanonical(proposal), "ascii").digest("hex");
}

/** The confirm need's field for an `act`: `consent_` + its first 24 hex characters. */
export function consentField(act: string): string {
  if (!ACT_RE.test(act)) throw new TypeError("act must be 'sha256:' followed by 64 lowercase hex characters");
  return "consent_" + act.slice(7, 31);
}

/** A deep, unfrozen copy of a validated proposal, for the wire. */
export function proposalForWire(proposal: Proposal): Record<string, unknown> {
  return structuredClone(proposal) as unknown as Record<string, unknown>;
}

// -- receipts -----------------------------------------------------------------

export interface VerifyReceiptOptions {
  /** Gjallar's raw 32-byte Ed25519 key, resolved from `issuerDid`. */
  readonly issuerKey?: Uint8Array;
  /** Every key `issuerDid`'s did.json lists; any one of them may have signed. */
  readonly issuerKeys?: readonly Uint8Array[];
  readonly issuerDid: string;
  /** This agent's own DID, derived from its public URL. */
  readonly agentDid: string;
  /** This request's task id. */
  readonly taskId: string;
  /** Unix seconds; the current time when omitted. */
  readonly now?: number;
}

/** A receipt that verified for this agent, this task and its proposal. */
export interface VerifiedReceipt {
  readonly compact: string;
  readonly jti: string;
  readonly tool: string;
  readonly act: string;
  readonly rdm: string;
  readonly taskId: string;
  readonly exp: number;
  readonly proposal: Proposal;
}

/** Why a receipt is ignored — Python's `ReceiptRejected.reason` codes. */
export type ReceiptRejection =
  | "consent_not_an_object"
  | "receipt_missing"
  | "malformed"
  | "bad_issuer_key"
  | "bad_signature"
  | "claims_unreadable"
  | "wrong_typ"
  | "wrong_iss"
  | "wrong_aud"
  | "wrong_task"
  | "bad_times"
  | "not_yet_valid"
  | "expired"
  | "missing_jti"
  | "missing_tool"
  | "missing_act"
  | "missing_rdm"
  | "proposal_invalid"
  | "act_mismatch"
  | "tool_mismatch";

export type ReceiptVerification =
  | { readonly ok: true; readonly receipt: VerifiedReceipt }
  | { readonly ok: false; readonly reason: ReceiptRejection };

const B64URL_RE = /^[A-Za-z0-9_-]+$/;
const ED25519_SPKI_PREFIX = Buffer.from("302a300506032b6570032100", "hex");
const STRING_CLAIMS = ["jti", "tool", "act", "rdm"] as const;

class Rejected extends Error {
  readonly reason: ReceiptRejection;
  constructor(reason: ReceiptRejection) {
    super(reason);
    this.reason = reason;
  }
}

/** Unpadded base64url, alphabet only (Python `_b64url`). */
function decodeB64url(part: string): Buffer {
  if (!B64URL_RE.test(part) || part.length % 4 === 1) throw new Rejected("malformed");
  return Buffer.from(part, "base64url");
}

/** Whether `issuerKey` signed `claimBytes`; throws "bad_issuer_key" for a
 * key that is not one. */
function signedBy(claimBytes: Buffer, signature: Buffer, issuerKey: Uint8Array): boolean {
  let key: ReturnType<typeof createPublicKey>;
  try {
    key = createPublicKey({
      key: Buffer.concat([ED25519_SPKI_PREFIX, Buffer.from(issuerKey)]),
      format: "der",
      type: "spki",
    });
  } catch {
    throw new Rejected("bad_issuer_key");
  }
  try {
    return cryptoVerify(null, claimBytes, key, signature);
  } catch {
    return false;
  }
}

/** The claim bytes as received, once their signature verified with one of
 * `issuerKeys`. */
function signedClaims(compact: string, issuerKeys: readonly Uint8Array[]): Record<string, unknown> {
  const parts = compact.split(".");
  if (parts.length !== 2) throw new Rejected("malformed");
  const claimBytes = decodeB64url(parts[0]!);
  const signature = decodeB64url(parts[1]!);
  if (issuerKeys.length === 0) throw new Rejected("bad_issuer_key");
  if (!issuerKeys.some((key) => signedBy(claimBytes, signature, key))) throw new Rejected("bad_signature");
  let claims: unknown;
  try {
    claims = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(claimBytes));
  } catch {
    throw new Rejected("claims_unreadable");
  }
  if (!isRecord(claims)) throw new Rejected("claims_unreadable");
  return claims;
}

function checkClaims(claims: Record<string, unknown>, opts: VerifyReceiptOptions): void {
  if (claims["typ"] !== CONSENT_RECEIPT_TYPE) throw new Rejected("wrong_typ");
  if (claims["iss"] !== opts.issuerDid) throw new Rejected("wrong_iss");
  if (!opts.agentDid || claims["aud"] !== opts.agentDid) throw new Rejected("wrong_aud");
  if (!opts.taskId || claims["taskId"] !== opts.taskId) throw new Rejected("wrong_task");
  const iat = claims["iat"];
  const exp = claims["exp"];
  if (!isSafeInteger(iat) || !isSafeInteger(exp)) throw new Rejected("bad_times");
  const now = opts.now ?? Date.now() / 1000;
  if (iat > now + RECEIPT_CLOCK_SKEW_S) throw new Rejected("not_yet_valid");
  if (!(now < exp)) throw new Rejected("expired");
  for (const name of STRING_CLAIMS) {
    const value = claims[name];
    if (typeof value !== "string" || value === "") throw new Rejected(`missing_${name}`);
  }
}

function approvedProposal(claims: Record<string, unknown>, proposal: unknown): Proposal {
  let approved: Proposal;
  try {
    approved = validateProposal(proposal);
  } catch {
    throw new Rejected("proposal_invalid");
  }
  if (claims["act"] !== proposalAct(approved)) throw new Rejected("act_mismatch");
  if (claims["tool"] !== approved.tool) throw new Rejected("tool_mismatch");
  return approved;
}

/**
 * Check `metadata.gjallar.consent` (`{receipt, proposal}`) for this agent
 * and task, and return the receipt it carries.
 *
 * The signature is checked over the claim bytes exactly as received — they
 * are never re-canonicalised — with Gjallar's keys (`issuerKey` and each of
 * `issuerKeys`; any one of them may have signed); then the claims must name
 * this issuer, this agent, this task and a live window, and the proposal
 * beside the receipt must be the one whose hash the receipt signs. Never
 * throws: the first check that fails is reported by its reason, and the
 * caller ignores the receipt (the guard then asks again).
 */
export function verifyReceipt(consent: unknown, opts: VerifyReceiptOptions): ReceiptVerification {
  try {
    if (!isRecord(consent)) throw new Rejected("consent_not_an_object");
    const compact = consent["receipt"];
    if (typeof compact !== "string") throw new Rejected("receipt_missing");
    const trusted = [...(opts.issuerKey === undefined ? [] : [opts.issuerKey]), ...(opts.issuerKeys ?? [])];
    const claims = signedClaims(compact, trusted);
    checkClaims(claims, opts);
    const proposal = approvedProposal(claims, consent["proposal"]);
    const receipt: VerifiedReceipt = Object.freeze({
      compact,
      jti: claims["jti"] as string,
      tool: claims["tool"] as string,
      act: claims["act"] as string,
      rdm: claims["rdm"] as string,
      taskId: opts.taskId,
      exp: claims["exp"] as number,
      proposal,
    });
    return { ok: true, receipt };
  } catch (error) {
    if (error instanceof Rejected) return { ok: false, reason: error.reason };
    throw error;
  }
}

// -- redeem -------------------------------------------------------------------

/** What `redeemReceipt` returns when it got no status it can read from Gjallar. */
export const REDEEM_UNAVAILABLE = "unavailable";
/**
 * Every status a redeem can name (Python's `REDEEM_STATUSES`). Any other
 * string came from a body this SDK does not control: it is returned as sent
 * but never logged as sent.
 */
export const REDEEM_STATUSES = [
  "redeemed",
  "already_redeemed",
  "revoked",
  "expired",
  "unknown",
  "invalid",
  REDEEM_UNAVAILABLE,
] as const;

/** Gjallar's answer to a redeem, or `unavailable`; only `redeemed` lets the
 * guarded tool run. */
export type RedeemStatus = (typeof REDEEM_STATUSES)[number] | (string & {});

export type RedeemFetch = (url: string, init: RequestInit) => Promise<Response>;

export interface RedeemOptions {
  /** Test seam; the global `fetch` when omitted. */
  readonly fetchImpl?: RedeemFetch;
  readonly timeoutMs?: number;
}

/** https, or http on a loopback host (a local Gjallar in development). */
function redeemUrlAllowed(rdm: string): boolean {
  let url: URL;
  try {
    url = new URL(rdm);
  } catch {
    return false;
  }
  const host = url.hostname;
  if (!host) return false;
  if (url.protocol === "https:") return true;
  return url.protocol === "http:" && (host === "localhost" || host === "[::1]" || /^127(\.\d{1,3}){3}$/.test(host));
}

/** The body as text, or null when it is larger than `cap` bytes (it is then
 * not read further). */
export async function readCapped(resp: Response, cap: number): Promise<string | null> {
  if (resp.body === null) return "";
  const reader = resp.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > cap) {
      await reader.cancel().catch(() => undefined);
      return null;
    }
    chunks.push(value);
  }
  return Buffer.concat(chunks).toString("utf-8");
}

/**
 * Spend the receipt with Gjallar and return the status it answered.
 *
 * `redeemed` means this call consumed it and the action may run now.
 * Gjallar's other answers are `already_redeemed`, `revoked`, `expired` and
 * `unknown`. `unavailable` stands for every case with no readable answer: a
 * redeem URL that is not https (plain http only on a loopback host), a
 * network error or the 5 s timeout, a status other than HTTP 200 (a redirect
 * is never followed), a body over 4 KB, or a body without a status. Never
 * throws.
 */
export async function redeemReceipt(rdm: string, compact: string, opts: RedeemOptions = {}): Promise<RedeemStatus> {
  if (!redeemUrlAllowed(rdm)) {
    logger.warning("consent redeem refused: the receipt's redeem URL is not https");
    return REDEEM_UNAVAILABLE;
  }
  const fetchImpl: RedeemFetch = opts.fetchImpl ?? ((url, init) => globalThis.fetch(url, init));
  let text: string | null;
  try {
    const resp = await fetchImpl(rdm, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ receipt: compact }),
      redirect: "manual",
      signal: AbortSignal.timeout(opts.timeoutMs ?? REDEEM_TIMEOUT_MS),
    });
    if (resp.status !== 200) {
      await resp.body?.cancel().catch(() => undefined);
      logger.warning(`consent redeem answered HTTP ${resp.status}`);
      return REDEEM_UNAVAILABLE;
    }
    text = await readCapped(resp, MAX_REDEEM_BODY_BYTES);
  } catch (exc) {
    logger.warning(`consent redeem failed: ${exc instanceof Error ? exc.name : typeof exc}`);
    return REDEEM_UNAVAILABLE;
  }
  if (text === null) {
    logger.warning(`consent redeem answered a body over ${MAX_REDEEM_BODY_BYTES} bytes`);
    return REDEEM_UNAVAILABLE;
  }
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    logger.warning("consent redeem answered a body that is not readable JSON");
    return REDEEM_UNAVAILABLE;
  }
  const status = isRecord(body) ? body["status"] : undefined;
  if (typeof status !== "string") {
    logger.warning("consent redeem answered no status");
    return REDEEM_UNAVAILABLE;
  }
  return status;
}
