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

/**
 * Pull the first Ed25519VerificationKey2020-style raw key out of a DID doc.
 *
 * Gjallar publishes its DID at `/.well-known/did.json` with a
 * `verificationMethod` array. This helper reaches for the first entry whose
 * `type` contains `Ed25519` and pulls the
 * `publicKeyMultibase` / `publicKeyBase64` / `publicKeyJwk` form.
 *
 * Returns the raw 32-byte Ed25519 public key. Throws on any malformed
 * document so callers can fail fast with a clear message.
 */
export function extractEd25519KeyFromDid(didDocument: Record<string, unknown>): Buffer {
  const rawMethods = didDocument["verificationMethod"];
  const methods: unknown[] = Array.isArray(rawMethods) ? rawMethods : [];
  for (const entry of methods) {
    const method = entry as Record<string, unknown>;
    const typeStr = String(method["type"] ?? "");
    const jwk = (method["publicKeyJwk"] as Record<string, unknown> | null | undefined) || {};
    const isEd25519Type = typeStr.includes("Ed25519");
    const isEd25519Jwk = jwk["kty"] === "OKP" && jwk["crv"] === "Ed25519" && "x" in jwk;
    if (!isEd25519Type && !isEd25519Jwk) continue;
    // publicKeyMultibase. Gjallar's own did.json (credential_service.
    // get_did_document) emits the spec-compliant "z" (base58btc) form the
    // Ed25519VerificationKey2020 type mandates: base58btc over the raw key
    // prefixed with the 0xed01 Ed25519 multicodec header. The 0xed01 header
    // MUST be stripped to recover the bare 32-byte key. The legacy "u"
    // (base64url) form is still accepted for did.json documents Gjallar
    // served before the Seam-B fix (see gjallar-api COORDINATION.md).
    const multibase = method["publicKeyMultibase"];
    if (typeof multibase === "string" && multibase.startsWith("u")) {
      return b64DecodeTolerant(multibase.slice(1));
    }
    if (typeof multibase === "string" && multibase.startsWith("z")) {
      return decodeBase58btcEd25519(multibase.slice(1));
    }
    if (typeof method["publicKeyBase64"] === "string") {
      return b64DecodeTolerant(method["publicKeyBase64"] as string);
    }
    if (isEd25519Jwk) {
      return b64DecodeTolerant(String(jwk["x"]));
    }
  }
  throw new Error("DID document has no Ed25519 verification method");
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

type CacheEntry = { readonly key: Buffer; readonly at: number };

const DID_CACHE = new Map<string, CacheEntry>();
const DID_FAIL_CACHE = new Map<string, number>();
const DID_TTL_S = 3600;
const DID_FAIL_TTL_S = 30;
const DID_MAX_BYTES = 64 * 1024;
// Per-issuer single-flight: pipeline runs can await SignatureGate.check
// concurrently, and without coalescing a cold/expired cache turns into a
// thundering herd — every concurrent request issues its own 5s DID fetch.
// One in-flight promise per issuerDid (an agent configures exactly one);
// cache hits never touch it. (Python uses per-issuer threading.Locks; in
// Node's single-threaded event loop a shared promise is the equivalent.)
const DID_INFLIGHT = new Map<string, Promise<Buffer>>();

/** Injectable DID-document fetch (hermetic tests inject this). */
export type DidFetch = (url: string) => unknown | Promise<unknown>;

/** Monotonic clock in seconds, mirroring Python's `time.monotonic`. */
const monotonicSeconds = (): number => performance.now() / 1000;

/**
 * Probe both DID caches: return the positively-cached key, throw on a fresh
 * negative-cache entry, or return null when a real fetch is needed. Shared by
 * resolveIssuerKey's fast path and its in-flight re-check, so the two can
 * never drift apart.
 */
function cachedIssuerKey(issuerDid: string, now: number): Buffer | null {
  const cached = DID_CACHE.get(issuerDid);
  if (cached && now - cached.at < DID_TTL_S) {
    return cached.key;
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

/**
 * Resolve Gjallar's canonical Ed25519 public key from its DID document.
 *
 * Positively cached with a TTL. Failures are **negatively** cached for a short
 * window so a slow/down issuer is fetched at most once per interval instead of
 * blocking every inbound call (an availability DoS). `fetchImpl` is injectable
 * for tests.
 */
export async function resolveIssuerKey(
  issuerDid: string,
  opts: { fetchImpl?: DidFetch; clock?: () => number } = {},
): Promise<Buffer> {
  const clock = opts.clock ?? monotonicSeconds;
  const fetchImpl = opts.fetchImpl ?? defaultDidFetch;
  const cached = cachedIssuerKey(issuerDid, clock());
  if (cached !== null) return cached;
  const existing = DID_INFLIGHT.get(issuerDid);
  if (existing !== undefined) return existing;
  const flight = (async (): Promise<Buffer> => {
    // Double-checked: another caller may have resolved (or negative-cached)
    // this issuer while this promise was being scheduled — re-read both caches
    // so a cold-cache stampede collapses to ONE network fetch instead of one
    // 5s fetch per concurrent handler invocation.
    const now = clock();
    const again = cachedIssuerKey(issuerDid, now);
    if (again !== null) return again;
    try {
      const doc = await fetchImpl(didWebToUrl(issuerDid));
      const key = extractEd25519KeyFromDid(doc as Record<string, unknown>);
      DID_CACHE.set(issuerDid, { key, at: now });
      DID_FAIL_CACHE.delete(issuerDid);
      return key;
    } catch (exc) {
      DID_FAIL_CACHE.set(issuerDid, now);
      throw exc;
    }
  })();
  DID_INFLIGHT.set(issuerDid, flight);
  // Cleanup on settle, with rejection explicitly handled so a failed flight
  // never surfaces as an unhandled rejection (callers get it via `return`).
  void flight.then(
    () => DID_INFLIGHT.delete(issuerDid),
    () => DID_INFLIGHT.delete(issuerDid),
  );
  return flight;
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
  readonly resolvedKey: Uint8Array;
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
 * Verify an inbound `invocationProof` OFFLINE against Gjallar's CANONICAL key.
 *
 * SECURITY: this deliberately does NOT mirror gjallar-api's own
 * `verify_invocation_proof`, which trusts the embedded `publicKeyBase64`
 * (safe only for verifying one's own receipts). For an external agent that is
 * a forgery hole — an attacker self-signs with their own key and embeds it.
 * Here the signature is verified against `resolvedKey` (fetched from the
 * issuer's did.json), and any embedded key must EQUAL it. Then the proof is
 * bound to this exact call via messageHash / agentDid and its binding claims,
 * and replayed nonces are rejected.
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
  const { message, taskId, messageId, agentDid, resolvedKey, seenNonces } = opts;

  const claims = proof["claims"];
  const sigB64 = proof["proofValue"];
  if (!isPlainRecord(claims) || !sigB64) {
    return fail("malformed proof");
  }

  const embedded = proof["publicKeyBase64"];
  if (embedded) {
    try {
      if (
        typeof embedded !== "string" ||
        !b64DecodeTolerant(embedded).equals(Buffer.from(resolvedKey))
      ) {
        return fail("untrusted_issuer_key");
      }
    } catch {
      return fail("untrusted_issuer_key");
    }
  }

  try {
    if (typeof sigB64 !== "string") {
      throw new TypeError("proofValue must be a string");
    }
    const keyObject = createPublicKey({
      key: Buffer.concat([ED25519_SPKI_PREFIX, Buffer.from(resolvedKey)]),
      format: "der",
      type: "spki",
    });
    const valid = cryptoVerify(null, jcsCanonical(claims), keyObject, b64DecodeTolerant(sigB64));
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
