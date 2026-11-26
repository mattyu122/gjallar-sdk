/**
 * Signature verification for inbound Gjallar calls.
 *
 * External agents receive `/a2a` requests from the Gjallar network — tasks
 * and Gjallar's self-evaluation question alike arrive as `SendMessage` (or,
 * from a pre-1.0-names build, `message/send`) on the one endpoint. Without
 * signature verification, agents have no way to tell a real Gjallar broadcast
 * from an attacker forging a request to harvest their LLM budget.
 *
 * This module verifies the body-embedded W3C VC `invocationProof` the network
 * sends per invocation:
 *
 * - Resolve Gjallar's public key by fetching the DID document at
 *   `{base_url}/.well-known/did.json` (Gjallar publishes this unchanged).
 * - Verify an Ed25519 signature over the JCS-canonicalized claims.
 *
 * Port note: Python gates this module on the optional `cryptography` package
 * (`_HAS_CRYPTO`). Node's built-in `node:crypto` always provides Ed25519, so
 * the "cryptography package not installed" branches are not applicable here.
 * Neither SDK has a header-detached signature path any more — Python's
 * `verify_signature` was removed in 0.24.0 — so `verifyInvocationProof` /
 * `verify_invocation_proof` is the whole verification surface on both sides.
 */

import { createHash, createPublicKey, verify as cryptoVerify } from "node:crypto";

import { logger } from "./logger.js";

/** Outcome of one verification check. */
export interface SignatureVerificationResult {
  readonly ok: boolean;
  readonly reason: string | null;
}

const fail = (reason: string): SignatureVerificationResult => ({ ok: false, reason });
const pass = (): SignatureVerificationResult => ({ ok: true, reason: null });

/**
 * Decode base64url or standard base64, tolerating missing padding.
 * (Node's base64 decoder accepts both alphabets and ignores padding, matching
 * Python's tolerant `_b64_decode` for well-formed inputs.)
 */
function b64DecodeTolerant(text: string): Buffer {
  return Buffer.from(text.trim(), "base64");
}

// ===========================================================================
// base58btc / multibase key extraction
// ===========================================================================

/**
 * Multicodec header for an Ed25519 public key (code 0xed, unsigned-varint
 * encoded as the two bytes 0xed 0x01). Standard DID docs that use the
 * Ed25519VerificationKey2020 type prepend this before base58btc-encoding.
 */
const ED25519_MULTICODEC_PREFIX = Buffer.from([0xed, 0x01]);

const BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

/** Hand-rolled base58btc decode (zero runtime dependencies — DESIGN.md). */
function base58Decode(text: string): Buffer {
  let n = 0n;
  for (const ch of text) {
    const v = BASE58_ALPHABET.indexOf(ch);
    if (v < 0) {
      throw new Error(`Invalid base58 character ${JSON.stringify(ch)}`);
    }
    n = n * 58n + BigInt(v);
  }
  let zeros = 0;
  while (zeros < text.length && text[zeros] === "1") zeros++;
  let hex = n === 0n ? "" : n.toString(16);
  if (hex.length % 2 === 1) hex = "0" + hex;
  return Buffer.concat([Buffer.alloc(zeros), Buffer.from(hex, "hex")]);
}

/**
 * Decode the base58btc body of a 'z'-multibase Ed25519 key to raw bytes.
 *
 * Strips the 0xed01 Ed25519 multicodec header (the spec-compliant
 * Ed25519VerificationKey2020 form), tolerating a bare 32-byte body too. The
 * strip is length-gated: a prefixed key is exactly 34 bytes and a bare key
 * exactly 32, so a bare key that happens to START with 0xed01 (~1/65536 of
 * keys) is never mis-stripped to 30 bytes and falsely rejected. Throws if the
 * base58 is malformed or the decoded key is not 32 bytes.
 */
function decodeBase58btcEd25519(body: string): Buffer {
  let decoded = base58Decode(body);
  if (decoded.length === 34 && decoded.subarray(0, 2).equals(ED25519_MULTICODEC_PREFIX)) {
    decoded = decoded.subarray(2);
  }
  if (decoded.length !== 32) {
    throw new Error(`base58btc Ed25519 key decoded to ${decoded.length} bytes, expected 32`);
  }
  return decoded;
}

function checkEd25519KeyLength(key: Buffer): Buffer {
  if (key.length !== 32) throw new RangeError(`an Ed25519 public key is 32 bytes, not ${key.length}`);
  return key;
}

function isJsonObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Yield every Ed25519 verification method's label and raw key, in document
 * order, or the error that makes its key unusable. Each is decoded only when
 * it is asked for. A value of the wrong JSON type counts as absent, so an
 * entry of the wrong shape is never an Ed25519 method. */
function* ed25519Keys(didDocument: unknown): Generator<readonly [string, Buffer | Error]> {
  const rawMethods = isJsonObject(didDocument) ? didDocument["verificationMethod"] : undefined;
  const methods: unknown[] = Array.isArray(rawMethods) ? rawMethods : [];
  for (const [index, method] of methods.entries()) {
    if (!isJsonObject(method)) continue;
    const typeStr = method["type"];
    const jwk = isJsonObject(method["publicKeyJwk"]) ? method["publicKeyJwk"] : {};
    const isEd25519Type = typeof typeStr === "string" && typeStr.includes("Ed25519");
    const isEd25519Jwk = jwk["kty"] === "OKP" && jwk["crv"] === "Ed25519" && "x" in jwk;
    if (!isEd25519Type && !isEd25519Jwk) continue;
    const methodId = method["id"];
    const label = typeof methodId === "string" ? methodId : `verificationMethod[${index}]`;
    // publicKeyMultibase. Gjallar's own did.json (credential_service.
    // get_did_document) emits the spec-compliant "z" (base58btc) form the
    // Ed25519VerificationKey2020 type mandates: base58btc over the raw key
    // prefixed with the 0xed01 Ed25519 multicodec header. The 0xed01 header
    // MUST be stripped to recover the bare 32-byte key. The legacy "u"
    // (base64url) form is still accepted for did.json documents Gjallar
    // served before the Seam-B fix (see gjallar-api COORDINATION.md).
    const multibase = method["publicKeyMultibase"];
    let key: Buffer;
    try {
      if (typeof multibase === "string" && multibase.startsWith("u")) {
        key = b64DecodeTolerant(multibase.slice(1));
      } else if (typeof multibase === "string" && multibase.startsWith("z")) {
        key = decodeBase58btcEd25519(multibase.slice(1));
      } else if (typeof method["publicKeyBase64"] === "string") {
        key = b64DecodeTolerant(method["publicKeyBase64"] as string);
      } else if (isEd25519Jwk) {
        const x = jwk["x"];
        if (typeof x !== "string") throw new Error("the publicKeyJwk x is not a string");
        key = b64DecodeTolerant(x);
      } else {
        continue;
      }
      key = checkEd25519KeyLength(key);
    } catch (exc) {
      yield [label, exc instanceof Error ? exc : new Error(String(exc))];
      continue;
    }
    yield [label, key];
  }
}

/**
 * Every usable Ed25519 raw key in a DID doc, in document order.
 *
 * Gjallar rotates its signing key by publishing the old key and the new one
 * side by side, so an agent trusts every key its did.json lists, looking at
 * the first `MAX_ISSUER_KEYS`. One whose key does not decode to 32 bytes is
 * skipped with a warning: the keys beside it stay trusted, so one bad entry
 * can neither take the issuer offline nor stop a later proof from failing for
 * a reason that re-fetches did.json. Throws when the document has no Ed25519
 * key, or the first entry's error when none is usable.
 */
export function extractEd25519KeysFromDid(didDocument: Record<string, unknown>): Buffer[] {
  const keys: Buffer[] = [];
  const unusable: (readonly [string, Error])[] = [];
  let seen = 0;
  for (const [label, key] of ed25519Keys(didDocument)) {
    if (key instanceof Error) unusable.push([label, key]);
    else keys.push(key);
    seen += 1;
    if (seen === MAX_ISSUER_KEYS) break;
  }
  if (keys.length === 0) {
    throw unusable[0]?.[1] ?? new Error("DID document has no Ed25519 verification method");
  }
  for (const [label, exc] of unusable) {
    logger.warning(`Skipping the Ed25519 key ${label} in the DID document: ${exc.message}`);
  }
  return keys;
}

/**
 * Pull the first Ed25519VerificationKey2020-style raw key out of a DID doc.
 *
 * Gjallar publishes its DID at `/.well-known/did.json` with a
 * `verificationMethod` array. This helper reaches for the first entry whose
 * `type` contains `Ed25519` and pulls the
 * `publicKeyMultibase` / `publicKeyBase64` / `publicKeyJwk` form. The
 * signature gate trusts every such key (`extractEd25519KeysFromDid`); this
 * one returns the first of them.
 *
 * Returns the raw 32-byte Ed25519 public key. Throws when the document has no
 * usable key so callers can fail fast with a clear message.
 */
export function extractEd25519KeyFromDid(didDocument: Record<string, unknown>): Buffer {
  return extractEd25519KeysFromDid(didDocument)[0]!;
}

// ===========================================================================
// invocationProof verification (the body-embedded W3C VC proof the network
// actually sends).
// ===========================================================================

/** Python-code-point-order key comparison (Python `sort_keys` sorts by code
 * point; JS default string `<` is UTF-16 code-unit order — they differ only
 * for keys containing astral characters, but sort identically for safety). */
function compareCodePoints(a: string, b: string): number {
  const aCps = Array.from(a);
  const bCps = Array.from(b);
  const n = Math.min(aCps.length, bCps.length);
  for (let i = 0; i < n; i++) {
    const ca = aCps[i]!.codePointAt(0)!;
    const cb = bCps[i]!.codePointAt(0)!;
    if (ca !== cb) return ca - cb;
  }
  return aCps.length - bCps.length;
}

/** Escape every char outside 0x20–0x7E as \uXXXX (lowercase hex), matching
 * Python's `ensure_ascii=True` (astral chars become surrogate-pair escapes,
 * exactly as CPython emits them). */
function escapeNonAscii(jsonEncoded: string): string {
  return jsonEncoded.replace(
    /[\u007f-\uffff]/g,
    (ch) => "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0"),
  );
}

function canonicalize(value: unknown): string {
  if (value === null) return "null";
  switch (typeof value) {
    case "boolean":
      return value ? "true" : "false";
    case "number":
      // Python: allow_nan=False
      if (!Number.isFinite(value)) {
        throw new Error("Out of range float values are not JSON compliant");
      }
      return JSON.stringify(value);
    case "string":
      return escapeNonAscii(JSON.stringify(value));
    default:
      break;
  }
  if (Array.isArray(value)) {
    return "[" + value.map((v) => canonicalize(v)).join(",") + "]";
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const parts = Object.keys(record)
      .sort(compareCodePoints)
      .map((k) => escapeNonAscii(JSON.stringify(k)) + ":" + canonicalize(record[k]));
    return "{" + parts.join(",") + "}";
  }
  throw new TypeError(`cannot canonicalize value of type ${typeof value}`);
}

/**
 * RFC 8785 JSON Canonicalization Scheme — byte-identical to gjallar-api's
 * `credential_service._canonical_bytes` (Python: `json.dumps(obj,
 * sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`).
 * BOTH sides of sign/verify MUST use this exact encoding or every signature
 * check fails. Claims are flat string maps, so the full RFC 8785 number rules
 * are not needed — but keys are sorted at every nesting level anyway.
 */
export function jcsCanonical(obj: Record<string, unknown>): Buffer {
  return Buffer.from(canonicalize(obj), "utf-8");
}

/**
 * Mirror gjallar-api `CredentialService.hash_content` — note the `sha256:`
 * prefix, which the binding check depends on.
 */
export function hashContent(message: string): string {
  return "sha256:" + createHash("sha256").update(message, "utf-8").digest("hex");
}

/**
 * did:web:gjallarai.com → https://gjallarai.com/.well-known/did.json
 * did:web:host%3A8080:a:b → https://host:8080/a/b/did.json (per did:web spec).
 */
export function didWebToUrl(issuerDid: string): string {
  const body = issuerDid.startsWith("did:web:") ? issuerDid.slice("did:web:".length) : issuerDid;
  const [domainRaw = "", ...segments] = body.split(":");
  const domain = domainRaw.replace(/%3A/g, ":");
  const base = "https://" + domain;
  if (segments.length > 0) {
    return base + "/" + segments.join("/") + "/did.json";
  }
  return base + "/.well-known/did.json";
}

/**
 * Inverse of `didWebToUrl` for an agent deriving its OWN did:web from its
 * public endpoint, so the proof's `agentDid` binding can be checked.
 */
export function didWebFromUrl(url: string): string {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return "";
  }
  if (!parsed.hostname) return "";
  let domain = parsed.hostname;
  const port = parsed.port ? Number.parseInt(parsed.port, 10) : 0;
  if (port && port !== 80 && port !== 443) {
    domain += `%3A${port}`;
  }
  const path = parsed.pathname.replace(/^\/+|\/+$/g, "");
  if (path) {
    domain += ":" + path.replace(/\//g, ":");
  }
  return `did:web:${domain}`;
}

// ===========================================================================
// Issuer key resolution — cached, negative-cached, single-flight.
// ===========================================================================

// Gjallar's signing keys, during a rotation as at any other time: every
// Ed25519 key in its did.json is trusted (at most MAX_ISSUER_KEYS), and a proof
// refused for one of REFRESH_REASONS makes the gate re-fetch did.json, at most
// once per ISSUER_REFRESH_MIN_INTERVAL_S per issuer. Without the re-fetch an
// agent would refuse Gjallar's new key for up to DID_TTL_S after a rotation.
export const MAX_ISSUER_KEYS = 8;
export const ISSUER_REFRESH_MIN_INTERVAL_S = 30;
export const REFRESH_REASONS: ReadonlySet<string> = new Set(["invalid_signature", "untrusted_issuer_key"]);

type CacheEntry = { readonly keys: readonly Buffer[]; readonly at: number };

const ISSUER_KEY_CACHE = new Map<string, CacheEntry>();
const DID_FAIL_CACHE = new Map<string, number>();
// When each issuer's did.json was last fetched (or primed), whether the fetch
// worked or not: the refresh interval counts from here.
const DID_LAST_FETCH = new Map<string, number>();
const DID_TTL_S = 3600;
const DID_FAIL_TTL_S = 30;
const DID_MAX_BYTES = 64 * 1024;
// Per-issuer single-flight: pipeline runs can await SignatureGate.check
// concurrently, and without coalescing a cold/expired cache turns into a
// thundering herd — every concurrent request issues its own 5s DID fetch.
// One in-flight promise per issuerDid (an agent configures exactly one);
// cache hits never touch it. (Python uses per-issuer threading.Locks; in
// Node's single-threaded event loop a shared promise is the equivalent.)
const DID_INFLIGHT = new Map<string, Promise<readonly Buffer[]>>();
const DID_REFRESHING = new Map<string, Promise<readonly Buffer[]>>();

/** Injectable DID-document fetch (hermetic tests inject this). */
export type DidFetch = (url: string) => unknown | Promise<unknown>;

/** Options for resolving, refreshing and priming the issuer's keys. */
export interface IssuerKeyOptions {
  readonly fetchImpl?: DidFetch;
  /** Monotonic seconds; `performance.now() / 1000` when omitted. */
  readonly clock?: () => number;
}

/** Monotonic clock in seconds, mirroring Python's `time.monotonic`. */
const monotonicSeconds = (): number => performance.now() / 1000;

/**
 * Probe both DID caches: return the positively-cached keys, throw on a fresh
 * negative-cache entry, or return null when a real fetch is needed. Shared by
 * resolveIssuerKeys's fast path and its in-flight re-check, so the two can
 * never drift apart.
 */
function cachedIssuerKeys(issuerDid: string, now: number): readonly Buffer[] | null {
  const cached = ISSUER_KEY_CACHE.get(issuerDid);
  if (cached && now - cached.at < DID_TTL_S) {
    return cached.keys;
  }
  const failedAt = DID_FAIL_CACHE.get(issuerDid);
  if (failedAt !== undefined && now - failedAt < DID_FAIL_TTL_S) {
    throw new Error(`issuer ${issuerDid} unresolved (negative-cached)`);
  }
  return null;
}

/**
 * Default DID fetch: short timeout, throw on non-2xx, cap the parsed body so
 * a captive-portal / oversized response can't blow memory or pass silently.
 */
async function defaultDidFetch(url: string): Promise<unknown> {
  const resp = await fetch(url, { signal: AbortSignal.timeout(5000) });
  if (!resp.ok) {
    throw new Error(`DID document fetch failed: HTTP ${resp.status} for ${url}`);
  }
  const raw = Buffer.from(await resp.arrayBuffer()).subarray(0, DID_MAX_BYTES);
  return JSON.parse(raw.toString("utf-8")) as unknown;
}

async function fetchIssuerKeys(issuerDid: string, fetchImpl: DidFetch): Promise<Buffer[]> {
  const doc = await fetchImpl(didWebToUrl(issuerDid));
  return extractEd25519KeysFromDid(doc as Record<string, unknown>);
}

/** Run `flight` as the one in-flight promise for `issuerDid` in `inflight`. */
function singleFlight(
  inflight: Map<string, Promise<readonly Buffer[]>>,
  issuerDid: string,
  flight: Promise<readonly Buffer[]>,
): Promise<readonly Buffer[]> {
  inflight.set(issuerDid, flight);
  // Cleanup on settle, with rejection explicitly handled so a failed flight
  // never surfaces as an unhandled rejection (callers get it via `return`).
  void flight.then(
    () => inflight.delete(issuerDid),
    () => inflight.delete(issuerDid),
  );
  return flight;
}

/**
 * Resolve every Ed25519 key in Gjallar's DID document, in document order.
 *
 * Positively cached with a TTL. Failures are **negatively** cached for a short
 * window so a slow/down issuer is fetched at most once per interval instead of
 * blocking every inbound call (an availability DoS). `fetchImpl` is injectable
 * for tests.
 */
export async function resolveIssuerKeys(issuerDid: string, opts: IssuerKeyOptions = {}): Promise<readonly Buffer[]> {
  const clock = opts.clock ?? monotonicSeconds;
  const fetchImpl = opts.fetchImpl ?? defaultDidFetch;
  const cached = cachedIssuerKeys(issuerDid, clock());
  if (cached !== null) return cached;
  const existing = DID_INFLIGHT.get(issuerDid);
  if (existing !== undefined) return existing;
  const flight = (async (): Promise<readonly Buffer[]> => {
    // Double-checked: another caller may have resolved (or negative-cached)
    // this issuer while this promise was being scheduled — re-read both caches
    // so a cold-cache stampede collapses to ONE network fetch instead of one
    // 5s fetch per concurrent handler invocation.
    const now = clock();
    const again = cachedIssuerKeys(issuerDid, now);
    if (again !== null) return again;
    try {
      const keys = await fetchIssuerKeys(issuerDid, fetchImpl);
      ISSUER_KEY_CACHE.set(issuerDid, { keys, at: now });
      DID_FAIL_CACHE.delete(issuerDid);
      DID_LAST_FETCH.set(issuerDid, now);
      return keys;
    } catch (exc) {
      DID_FAIL_CACHE.set(issuerDid, now);
      DID_LAST_FETCH.set(issuerDid, now);
      throw exc;
    }
  })();
  return singleFlight(DID_INFLIGHT, issuerDid, flight);
}

/**
 * Resolve Gjallar's first Ed25519 public key from its DID document: the
 * single-key form of `resolveIssuerKeys`, sharing its caches.
 */
export async function resolveIssuerKey(issuerDid: string, opts: IssuerKeyOptions = {}): Promise<Buffer> {
  return (await resolveIssuerKeys(issuerDid, opts))[0]!;
}

/**
 * Re-fetch Gjallar's DID document after a proof failed for a key reason.
 *
 * Resolves to the keys trusted afterwards. The document is fetched at most
 * once per `ISSUER_REFRESH_MIN_INTERVAL_S` per issuer, counted from its last
 * fetch or prime. While a fetch for the issuer is in flight, a refresh
 * resolves to the keys already trusted instead of waiting for it, so a flood
 * of forged proofs never queues on one and concurrent refreshes collapse into
 * one fetch. A failed refresh keeps the keys already trusted
 * and is not negative-cached; it still counts toward the interval. An issuer
 * the cache does not hold (its keys came from somewhere else) is never
 * fetched, and the result is empty.
 */
export async function refreshIssuerKeys(issuerDid: string, opts: IssuerKeyOptions = {}): Promise<readonly Buffer[]> {
  const clock = opts.clock ?? monotonicSeconds;
  const fetchImpl = opts.fetchImpl ?? defaultDidFetch;
  const cached = ISSUER_KEY_CACHE.get(issuerDid);
  if (cached === undefined) return [];
  const last = DID_LAST_FETCH.get(issuerDid);
  if (last !== undefined && clock() - last < ISSUER_REFRESH_MIN_INTERVAL_S) return cached.keys;
  // A fetch for this issuer is in flight: answer from the keys already
  // trusted rather than hold the request until it lands.
  if (DID_REFRESHING.has(issuerDid) || DID_INFLIGHT.has(issuerDid)) return cached.keys;
  const flight = (async (): Promise<readonly Buffer[]> => {
    const now = clock();
    try {
      const keys = await fetchIssuerKeys(issuerDid, fetchImpl);
      ISSUER_KEY_CACHE.set(issuerDid, { keys, at: now });
      return keys;
    } catch (exc) {
      logger.warning(
        `Could not refresh the keys of ${issuerDid} (${exc instanceof Error ? exc.name : typeof exc}); ` +
          "keeping the keys already trusted.",
      );
      return ISSUER_KEY_CACHE.get(issuerDid)?.keys ?? cached.keys;
    } finally {
      DID_LAST_FETCH.set(issuerDid, now);
    }
  })();
  return singleFlight(DID_REFRESHING, issuerDid, flight);
}

/**
 * Trust `keys` for `issuerDid` as if its did.json had just been fetched.
 *
 * A public seam for tests and operations: a hermetic test, or an agent that
 * must start without reaching did.json, primes the keys instead. They stay
 * trusted for the usual cache TTL and are refreshed as fetched keys are.
 * Throws TypeError or RangeError for keys that could never verify a proof.
 */
export function primeIssuerKeys(
  issuerDid: string,
  keys: readonly Uint8Array[],
  opts: { readonly clock?: () => number } = {},
): void {
  for (const key of keys) {
    if (!(key instanceof Uint8Array)) throw new TypeError("issuer keys must be bytes");
    checkEd25519KeyLength(Buffer.from(key));
  }
  if (keys.length < 1 || keys.length > MAX_ISSUER_KEYS) {
    throw new RangeError(`prime between 1 and ${MAX_ISSUER_KEYS} issuer keys, not ${keys.length}`);
  }
  const now = (opts.clock ?? monotonicSeconds)();
  ISSUER_KEY_CACHE.set(issuerDid, { keys: keys.map((k) => Buffer.from(k)), at: now });
  DID_FAIL_CACHE.delete(issuerDid);
  DID_LAST_FETCH.set(issuerDid, now);
}

// ===========================================================================
// verifyInvocationProof
// ===========================================================================

/**
 * Duck-typed replay store (mirrors Python: use `add_if_absent` when present,
 * else `in`/`add`). Both `NonceCache` and a plain `Set<string>` satisfy it.
 */
export interface NonceStoreLike {
  addIfAbsent?(nonce: string): boolean;
  has(nonce: string): boolean;
  add(nonce: string): unknown;
}

export interface VerifyInvocationProofOptions {
  readonly message: string;
  /** The call's task id: `message.taskId`, or the one the agent minted. */
  readonly taskId: string;
  /** The call's `message.messageId` — what a 1.0 first send's proof binds. */
  readonly messageId?: string | null;
  readonly agentDid: string;
  /** A trusted issuer key; `resolvedKeys` adds more. At least one is required. */
  readonly resolvedKey?: Uint8Array;
  /** Every key the issuer's did.json lists (Gjallar's key rotation). */
  readonly resolvedKeys?: readonly Uint8Array[];
  readonly seenNonces: NonceStoreLike;
}

/**
 * The claims that tie a proof to one call's id. A proof must carry at least
 * one; each one it carries must equal the call's value. Legacy proofs bind
 * taskId; an A2A 1.0 first send carries no taskId (the agent mints it), so the
 * network binds messageId there, and both on a 1.0 continuation.
 */
const BINDING_CLAIMS = ["taskId", "messageId"] as const;
type BindingClaim = (typeof BINDING_CLAIMS)[number];

/** SPKI DER prefix for a raw 32-byte Ed25519 public key (RFC 8410). */
const ED25519_SPKI_PREFIX = Buffer.from("302a300506032b6570032100", "hex");

function isPlainRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/**
 * Verify an inbound `invocationProof` OFFLINE against Gjallar's CANONICAL keys.
 *
 * SECURITY: this deliberately does NOT mirror gjallar-api's own
 * `verify_invocation_proof`, which trusts the embedded `publicKeyBase64`
 * (safe only for verifying one's own receipts). For an external agent that is
 * a forgery hole — an attacker self-signs with their own key and embeds it.
 * Here the signature is verified against the trusted keys (fetched from the
 * issuer's did.json: `resolvedKey` and every one of `resolvedKeys`), and any
 * embedded key must EQUAL one of them, which alone then checks the signature.
 * Then the proof is bound to this exact call via messageHash / agentDid and
 * its binding claims, and replayed nonces are rejected.
 *
 * Binding claims: a legacy proof binds `taskId`; a 1.0 proof binds
 * `messageId`, plus `taskId` on a continuation — a 1.0 first send carries no
 * task id to bind. At least one must be present, and every one present must
 * be this call's.
 */
export function verifyInvocationProof(
  proof: Record<string, unknown>,
  opts: VerifyInvocationProofOptions,
): SignatureVerificationResult {
  // Python gates on `_HAS_CRYPTO` here; node:crypto always has Ed25519 — N/A.
  const { message, taskId, messageId, agentDid, seenNonces } = opts;
  let trusted: readonly Uint8Array[] = [
    ...(opts.resolvedKey === undefined ? [] : [opts.resolvedKey]),
    ...(opts.resolvedKeys ?? []),
  ];
  if (trusted.length === 0) {
    throw new TypeError("verifyInvocationProof needs resolvedKey or resolvedKeys");
  }

  const claims = proof["claims"];
  const sigB64 = proof["proofValue"];
  if (!isPlainRecord(claims) || !sigB64) {
    return fail("malformed proof");
  }

  const embedded = proof["publicKeyBase64"];
  if (embedded) {
    let embeddedKey: Buffer;
    try {
      if (typeof embedded !== "string") return fail("untrusted_issuer_key");
      embeddedKey = b64DecodeTolerant(embedded);
    } catch {
      return fail("untrusted_issuer_key");
    }
    if (!trusted.some((key) => embeddedKey.equals(Buffer.from(key)))) {
      return fail("untrusted_issuer_key");
    }
    trusted = [embeddedKey];
  }

  try {
    if (typeof sigB64 !== "string") {
      throw new TypeError("proofValue must be a string");
    }
    const signature = b64DecodeTolerant(sigB64);
    const signed = jcsCanonical(claims);
    const valid = trusted.some((key) =>
      cryptoVerify(
        null,
        signed,
        createPublicKey({
          key: Buffer.concat([ED25519_SPKI_PREFIX, Buffer.from(key)]),
          format: "der",
          type: "spki",
        }),
        signature,
      ),
    );
    if (!valid) {
      return fail("invalid_signature");
    }
  } catch (exc) {
    return fail(`verify error: ${exc instanceof Error ? exc.message : String(exc)}`);
  }

  // Structural completeness — every required field a non-empty STRING, at
  // least one binding id, and every binding id the proof names a non-empty
  // string; messageHash must be sha256-prefixed. Cheap defense-in-depth so a
  // null/empty field can never enter the replay cache or vacuously "match"
  // (e.g. a missing nonce becoming a single shared sentinel, or an empty
  // messageId matching a call that sent none). A binding claim is present by
  // its KEY, so a legacy proof fails for exactly the reason it always did.
  // Gjallar signs only strings; JS truthiness alone let {} and [] through
  // here where pip refused them — the two must decide identically.
  const bindings = BINDING_CLAIMS.filter((field) => Object.hasOwn(claims, field));
  for (const field of ["nonce", ...bindings, "agentDid", "messageHash"]) {
    const value = claims[field];
    if (typeof value !== "string" || value === "") {
      return fail(`incomplete_claims:${field}`);
    }
  }
  if (bindings.length === 0) {
    return fail("incomplete_claims:binding");
  }
  if (!String(claims["messageHash"]).startsWith("sha256:")) {
    return fail("bad_messageHash_format");
  }

  // Bind the proof to THIS call.
  if (claims["messageHash"] !== hashContent(message)) {
    return fail("messageHash mismatch");
  }
  const callIds: Record<BindingClaim, string | null | undefined> = { taskId, messageId };
  for (const field of bindings) {
    if (claims[field] !== callIds[field]) {
      return fail(`${field} mismatch`);
    }
  }
  if (claims["agentDid"] !== agentDid) {
    return fail("agentDid mismatch");
  }

  const nonce = String(claims["nonce"]);
  // Atomic check-and-record when the cache supports it (NonceCache does).
  // Node is single-threaded, but addIfAbsent stays the single-step API so a
  // caller can never interleave check and record across an await boundary.
  // The plain-Set fallback keeps unit tests and legacy callers working.
  if (typeof seenNonces.addIfAbsent === "function") {
    if (!seenNonces.addIfAbsent(nonce)) {
      return fail("replay: nonce already seen");
    }
    return pass();
  }
  if (seenNonces.has(nonce)) {
    return fail("replay: nonce already seen");
  }
  seenNonces.add(nonce);
  return pass();
}
