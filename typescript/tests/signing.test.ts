/**
 * invocationProof verification — mirrors ../tests/test_signature_verify.py
 * (Tasks 13–15 + the resolver caching/single-flight behaviors). The gate-level
 * (server-integration) assertions from the Python suite live in
 * tests/harness.test.ts against SignatureGate directly.
 */

import { readFileSync } from "node:fs";
import { createPrivateKey, createPublicKey, generateKeyPairSync, sign as cryptoSign } from "node:crypto";
import type { KeyObject } from "node:crypto";
import { afterEach, describe, expect, it, vi } from "vitest";

import { HarnessConfig } from "../src/harness/config.js";
import type { GuardContext } from "../src/harness/config.js";
import { HarnessReject } from "../src/harness/errors.js";
import { SignatureGate } from "../src/harness/signature.js";
import {
  ISSUER_REFRESH_MIN_INTERVAL_S,
  MAX_ISSUER_KEYS,
  REFRESH_REASONS,
  didWebFromUrl,
  didWebToUrl,
  extractEd25519KeyFromDid,
  extractEd25519KeysFromDid,
  hashContent,
  jcsCanonical,
  primeIssuerKeys,
  refreshIssuerKeys,
  resolveIssuerKey,
  resolveIssuerKeys,
  verifyInvocationProof,
} from "../src/signing.js";

const VEC = JSON.parse(
  readFileSync(new URL("../../tests/vectors/invocation_proof.json", import.meta.url), "utf-8"),
) as {
  message: string;
  task_id: string;
  agent_did: string;
  issuer_public_key_b64: string;
  did_document: Record<string, unknown>;
  invocationProof: Record<string, unknown> & { claims: Record<string, string> };
};

function resolvedKey(): Buffer {
  return extractEd25519KeyFromDid(VEC.did_document);
}

// --- test helpers ------------------------------------------------------------

const B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

/** Minimal base58btc ENCODE (test-only; the SDK only decodes). */
function b58encode(buf: Uint8Array): string {
  let n = 0n;
  for (const b of buf) n = (n << 8n) | BigInt(b);
  let body = "";
  while (n > 0n) {
    body = B58_ALPHABET[Number(n % 58n)] + body;
    n /= 58n;
  }
  let zeros = 0;
  while (zeros < buf.length && buf[zeros] === 0) zeros++;
  return "1".repeat(zeros) + body;
}

function zDid(payload: Uint8Array): Record<string, unknown> {
  return {
    verificationMethod: [
      { type: "Ed25519VerificationKey2020", publicKeyMultibase: "z" + b58encode(payload) },
    ],
  };
}

function range(n: number, start = 0): Buffer {
  return Buffer.from(Array.from({ length: n }, (_, i) => (start + i) & 0xff));
}

interface FreshKeys {
  rawPub: Buffer;
  signB64url(claims: Record<string, unknown>): string;
}

function freshEd25519(): FreshKeys {
  const { publicKey, privateKey } = generateKeyPairSync("ed25519");
  const der = publicKey.export({ format: "der", type: "spki" });
  const rawPub = Buffer.from(der.subarray(der.length - 32));
  return {
    rawPub,
    signB64url: (claims) => Buffer.from(cryptoSign(null, jcsCanonical(claims), privateKey)).toString("base64url"),
  };
}

// --- Task 13: JCS ------------------------------------------------------------

describe("jcsCanonical", () => {
  it("matches the server canonicalization byte-for-byte", () => {
    const claims = { nonce: "n", taskId: "t", agentDid: "did:web:x", messageHash: "sha256:abc" };
    expect(jcsCanonical(claims).toString("utf-8")).toBe(
      '{"agentDid":"did:web:x","messageHash":"sha256:abc","nonce":"n","taskId":"t"}',
    );
  });

  it("escapes non-ASCII like Python ensure_ascii=True", () => {
    // json.dumps({"a": "café ☕"}, ensure_ascii=True, ...) == '{"a":"caf\\u00e9 \\u2615"}'
    expect(jcsCanonical({ a: "café ☕" }).toString("utf-8")).toBe('{"a":"caf\\u00e9 \\u2615"}');
  });

  it("sorts keys at every nesting level", () => {
    expect(jcsCanonical({ b: { z: 1, a: 2 }, a: [1, "x"] }).toString("utf-8")).toBe(
      '{"a":[1,"x"],"b":{"a":2,"z":1}}',
    );
  });
});

// --- Task 14: multibase key extraction ---------------------------------------

describe("extractEd25519KeyFromDid", () => {
  it("handles u-multibase (legacy base64url form)", () => {
    const raw = range(32);
    const u = "u" + raw.toString("base64url");
    const did = {
      verificationMethod: [{ type: "Ed25519VerificationKey2020", publicKeyMultibase: u }],
    };
    expect(extractEd25519KeyFromDid(did).equals(raw)).toBe(true);
  });

  it("handles z-multibase with the 0xed01 multicodec header", () => {
    // Spec-compliant Ed25519VerificationKey2020: 'z' base58btc over the raw
    // key prefixed with the 0xed01 multicodec header. The decoder MUST strip
    // that 2-byte header and return the bare 32-byte key — this is what
    // gjallar-api now serves at /.well-known/did.json (Seam B).
    const raw = range(32);
    const z = "z" + b58encode(Buffer.concat([Buffer.from([0xed, 0x01]), raw]));
    expect(z.startsWith("z6Mk")).toBe(true); // Ed25519 multicodec invariant
    const did = {
      verificationMethod: [{ type: "Ed25519VerificationKey2020", publicKeyMultibase: z }],
    };
    expect(extractEd25519KeyFromDid(did).equals(raw)).toBe(true);
  });

  it("tolerates a bare 32-byte z key", () => {
    const raw = range(32, 1);
    expect(extractEd25519KeyFromDid(zDid(raw)).equals(raw)).toBe(true);
  });

  it("does not strip a bare key starting with the multicodec bytes", () => {
    // Regression: the 0xed01 strip is length-gated. A bare 32-byte key that
    // legitimately STARTS with 0xed 0x01 (~1/65536 of keys) must be returned
    // intact, not mis-stripped to 30 bytes and rejected.
    const raw = Buffer.concat([Buffer.from([0xed, 0x01]), range(30)]);
    expect(extractEd25519KeyFromDid(zDid(raw)).equals(raw)).toBe(true);
  });

  it("rejects wrong-length z keys", () => {
    const bads = [
      Buffer.concat([Buffer.from([0xed, 0x01]), Buffer.alloc(31)]),
      Buffer.alloc(16),
      Buffer.alloc(33),
      Buffer.alloc(0),
    ];
    for (const bad of bads) {
      expect(() => extractEd25519KeyFromDid(zDid(bad))).toThrow(/expected 32/);
    }
  });

  it("rejects malformed base58 z keys", () => {
    // '0', 'O', 'I', 'l' are outside the base58 alphabet — must throw, never
    // silently resolve a key.
    const did = {
      verificationMethod: [
        { type: "Ed25519VerificationKey2020", publicKeyMultibase: "z0OIl+/=" },
      ],
    };
    expect(() => extractEd25519KeyFromDid(did)).toThrow();
  });

  it("throws on a document with no Ed25519 method", () => {
    expect(() => extractEd25519KeyFromDid({})).toThrow(
      "DID document has no Ed25519 verification method",
    );
  });

  it("resolves the golden DID document to the issuer key", () => {
    expect(resolvedKey().toString("base64url")).toBe(VEC.issuer_public_key_b64);
  });
});

// --- did:web <-> URL mapping -------------------------------------------------

describe("didWebToUrl / didWebFromUrl", () => {
  it("maps a bare domain to /.well-known/did.json", () => {
    expect(didWebToUrl("did:web:gjallar.io")).toBe("https://gjallar.io/.well-known/did.json");
  });

  it("maps encoded port + path segments per the did:web spec", () => {
    expect(didWebToUrl("did:web:host%3A8080:a:b")).toBe("https://host:8080/a/b/did.json");
  });

  it("derives did:web from a public URL", () => {
    expect(didWebFromUrl("https://bella.example.com")).toBe("did:web:bella.example.com");
    expect(didWebFromUrl("https://host:8080/a/b")).toBe("did:web:host%3A8080:a:b");
  });

  it("omits default ports 80 and 443", () => {
    expect(didWebFromUrl("http://host:80")).toBe("did:web:host");
    expect(didWebFromUrl("https://host:443")).toBe("did:web:host");
    expect(didWebFromUrl("http://host:443")).toBe("did:web:host");
  });

  it("returns empty string when there is no hostname", () => {
    expect(didWebFromUrl("")).toBe("");
    expect(didWebFromUrl("not a url")).toBe("");
    expect(didWebFromUrl("bella-italia.fly.dev")).toBe("");
  });
});

// --- resolveIssuerKey: caches + single-flight --------------------------------

function uDidDoc(raw: Buffer): Record<string, unknown> {
  return {
    verificationMethod: [
      { type: "Ed25519VerificationKey2020", publicKeyMultibase: "u" + raw.toString("base64url") },
    ],
  };
}

describe("resolveIssuerKey", () => {
  // Module-level caches persist across tests — every test uses a UNIQUE
  // issuer DID so each starts cold (same convention as the Python suite).

  it("coalesces concurrent cold-cache resolutions into ONE fetch (single-flight)", async () => {
    const raw = range(32);
    const doc = uDidDoc(raw);
    let calls = 0;
    const fetchImpl = async (): Promise<unknown> => {
      calls += 1;
      await new Promise((r) => setTimeout(r, 50)); // widen the stampede window
      return doc;
    };
    const issuer = "did:web:single-flight.example.com";
    const results = await Promise.all(
      Array.from({ length: 8 }, () => resolveIssuerKey(issuer, { fetchImpl })),
    );
    expect(calls).toBe(1);
    for (const r of results) expect(Buffer.from(r).equals(raw)).toBe(true);
  });

  it("positively caches the key for the TTL (3600s)", async () => {
    const raw = range(32);
    let calls = 0;
    let t = 0;
    const fetchImpl = (): unknown => {
      calls += 1;
      return uDidDoc(raw);
    };
    const clock = (): number => t;
    const issuer = "did:web:ttl-positive.example.com";
    expect((await resolveIssuerKey(issuer, { fetchImpl, clock })).equals(raw)).toBe(true);
    t = 3599;
    await resolveIssuerKey(issuer, { fetchImpl, clock });
    expect(calls).toBe(1); // still cached
    t = 3601;
    await resolveIssuerKey(issuer, { fetchImpl, clock });
    expect(calls).toBe(2); // expired → refetched
  });

  it("negatively caches failures for 30s, then retries", async () => {
    const raw = range(32);
    let calls = 0;
    let failing = true;
    let t = 0;
    const fetchImpl = (): unknown => {
      calls += 1;
      if (failing) throw new Error("issuer down");
      return uDidDoc(raw);
    };
    const clock = (): number => t;
    const issuer = "did:web:ttl-negative.example.com";
    await expect(resolveIssuerKey(issuer, { fetchImpl, clock })).rejects.toThrow("issuer down");
    expect(calls).toBe(1);
    // Within the 30s window: no second fetch, distinctive negative-cache error.
    t = 10;
    await expect(resolveIssuerKey(issuer, { fetchImpl, clock })).rejects.toThrow(
      `issuer ${issuer} unresolved (negative-cached)`,
    );
    expect(calls).toBe(1);
    // Past the window: real retry succeeds and clears the negative entry.
    failing = false;
    t = 45;
    expect((await resolveIssuerKey(issuer, { fetchImpl, clock })).equals(raw)).toBe(true);
    expect(calls).toBe(2);
  });
});

// --- Task 15: verifyInvocationProof ------------------------------------------

describe("verifyInvocationProof", () => {
  const golden = (over: Partial<{ message: string; taskId: string; agentDid: string }> = {}) =>
    verifyInvocationProof(VEC.invocationProof, {
      message: over.message ?? VEC.message,
      taskId: over.taskId ?? VEC.task_id,
      agentDid: over.agentDid ?? VEC.agent_did,
      resolvedKey: resolvedKey(),
      seenNonces: new Set<string>(),
    });

  it("accepts the valid golden proof", () => {
    expect(golden().ok).toBe(true);
  });

  it("fails the messageHash binding for a different message", () => {
    const res = golden({ message: "different message" });
    expect(res.ok).toBe(false);
    expect(res.reason ?? "").toContain("messageHash");
  });

  it("fails the agentDid binding for a foreign agent", () => {
    const res = golden({ agentDid: "did:web:attacker.example.com" });
    expect(res.ok).toBe(false);
    expect(res.reason ?? "").toContain("agentDid");
  });

  it("fails the taskId binding", () => {
    const res = golden({ taskId: "task-other" });
    expect(res.ok).toBe(false);
    expect(res.reason ?? "").toContain("taskId");
  });

  it("rejects a self-signed proof with an embedded foreign key", () => {
    // THE security property: an attacker self-signs valid-looking claims with
    // their OWN key and embeds it. The server's helper would accept this; the
    // SDK MUST reject it because it verifies against the canonical key, not
    // the embedded one.
    const attacker = freshEd25519();
    const claims = { ...VEC.invocationProof.claims };
    const forged: Record<string, unknown> = {
      ...VEC.invocationProof,
      claims,
      proofValue: attacker.signB64url(claims),
      publicKeyBase64: attacker.rawPub.toString("base64url"),
    };
    const res = verifyInvocationProof(forged, {
      message: VEC.message,
      taskId: VEC.task_id,
      agentDid: VEC.agent_did,
      resolvedKey: resolvedKey(),
      seenNonces: new Set<string>(),
    });
    expect(res.ok).toBe(false);
  });

  it("rejects the same forgery without an embedded key (invalid_signature)", () => {
    const attacker = freshEd25519();
    const claims = { ...VEC.invocationProof.claims };
    const forged: Record<string, unknown> = { claims, proofValue: attacker.signB64url(claims) };
    const res = verifyInvocationProof(forged, {
      message: VEC.message,
      taskId: VEC.task_id,
      agentDid: VEC.agent_did,
      resolvedKey: resolvedKey(),
      seenNonces: new Set<string>(),
    });
    expect(res.ok).toBe(false);
    expect(res.reason).toBe("invalid_signature");
  });

  it("rejects a replayed nonce", () => {
    const seen = new Set<string>();
    const first = verifyInvocationProof(VEC.invocationProof, {
      message: VEC.message,
      taskId: VEC.task_id,
      agentDid: VEC.agent_did,
      resolvedKey: resolvedKey(),
      seenNonces: seen,
    });
    const second = verifyInvocationProof(VEC.invocationProof, {
      message: VEC.message,
      taskId: VEC.task_id,
      agentDid: VEC.agent_did,
      resolvedKey: resolvedKey(),
      seenNonces: seen,
    });
    expect(first.ok).toBe(true);
    expect(second.ok).toBe(false);
    expect(second.reason ?? "").toContain("replay");
  });

  it("rejects incomplete claims even with a valid signature", () => {
    // Defense-in-depth: a validly-signed proof missing a binding field is
    // rejected (a null nonce can never enter the replay cache).
    const signer = freshEd25519();
    const claims = { nonce: "n1", taskId: "t", agentDid: "did:web:x" }; // missing messageHash
    const proof: Record<string, unknown> = { claims, proofValue: signer.signB64url(claims) };
    const res = verifyInvocationProof(proof, {
      message: "m",
      taskId: "t",
      agentDid: "did:web:x",
      resolvedKey: signer.rawPub,
      seenNonces: new Set<string>(),
    });
    expect(res.ok).toBe(false);
    expect(res.reason ?? "").toContain("incomplete_claims");
  });

  it("rejects a proof without claims or proofValue as malformed", () => {
    const bare = verifyInvocationProof({}, {
      message: "m",
      taskId: "t",
      agentDid: "did:web:x",
      resolvedKey: resolvedKey(),
      seenNonces: new Set<string>(),
    });
    expect(bare.ok).toBe(false);
    expect(bare.reason).toBe("malformed proof");
  });

  it("rejects a non-sha256-prefixed messageHash", () => {
    const signer = freshEd25519();
    const claims = {
      nonce: "n1",
      taskId: "t",
      agentDid: "did:web:x",
      messageHash: "md5:abc",
    };
    const proof: Record<string, unknown> = { claims, proofValue: signer.signB64url(claims) };
    const res = verifyInvocationProof(proof, {
      message: "m",
      taskId: "t",
      agentDid: "did:web:x",
      resolvedKey: signer.rawPub,
      seenNonces: new Set<string>(),
    });
    expect(res.ok).toBe(false);
    expect(res.reason).toBe("bad_messageHash_format");
  });
});

/**
 * A 1.0 first send carries no taskId, so Gjallar's proof binds the call by the
 * other per-call identifier the message always carries: its messageId (design
 * R5). Legacy proofs, `{nonce, taskId, agentDid, messageHash}`, verify exactly
 * as before — the golden vector above is one.
 */
describe("verifyInvocationProof — the messageId binding", () => {
  const AGENT = "did:web:bella.example.com";
  const MESSAGE = "Book a table for four";

  const BASE_CLAIMS = { nonce: "n-1", agentDid: AGENT, messageHash: hashContent(MESSAGE) };

  /** Sign exactly `claims` with a fresh key, and verify them against this call. */
  function verifyExactly(claims: Record<string, unknown>, call: { taskId?: string; messageId?: string } = {}) {
    const signer = freshEd25519();
    return verifyInvocationProof({ claims, proofValue: signer.signB64url(claims) }, {
      message: MESSAGE,
      taskId: call.taskId ?? "minted-by-the-agent",
      messageId: call.messageId,
      agentDid: AGENT,
      resolvedKey: signer.rawPub,
      seenNonces: new Set<string>(),
    });
  }

  /** The base claims plus `binding`, verified against this call. */
  const verify = (binding: Record<string, unknown>, call: { taskId?: string; messageId?: string } = {}) =>
    verifyExactly({ ...BASE_CLAIMS, ...binding }, call);

  it("accepts a first send bound by messageId alone", () => {
    expect(verify({ messageId: "m-1" }, { messageId: "m-1" })).toEqual({ ok: true, reason: null });
  });

  it("accepts a continuation bound by both", () => {
    expect(verify({ messageId: "m-2", taskId: "t-9" }, { messageId: "m-2", taskId: "t-9" }).ok).toBe(true);
  });

  it("still accepts a legacy proof with no messageId claim, whatever the message's id", () => {
    expect(verify({ taskId: "t-1" }, { taskId: "t-1", messageId: "anything" }).ok).toBe(true);
  });

  it("rejects a messageId that is not this call's", () => {
    expect(verify({ messageId: "m-1" }, { messageId: "m-other" })).toEqual({
      ok: false,
      reason: "messageId mismatch",
    });
  });

  // An absent call value must not vacuously match anything.
  it("rejects a messageId claim on a call whose message carries none", () => {
    expect(verify({ messageId: "m-1" }).reason).toBe("messageId mismatch");
  });

  it("rejects a taskId that is not this call's, even beside a matching messageId", () => {
    expect(verify({ messageId: "m-1", taskId: "t-1" }, { messageId: "m-1", taskId: "t-2" }).reason).toBe(
      "taskId mismatch",
    );
  });

  it("rejects a proof binding no call at all", () => {
    expect(verify({}, { messageId: "", taskId: "" })).toEqual({
      ok: false,
      reason: "incomplete_claims:binding",
    });
  });

  // A binding claim the proof names must carry a value: an empty messageId
  // would otherwise vacuously match a call that sent none. An empty taskId is
  // refused with the reason it always had.
  it.each<[Record<string, unknown>, string]>([
    [{ taskId: "" }, "incomplete_claims:taskId"],
    [{ messageId: "" }, "incomplete_claims:messageId"],
    [{ taskId: "", messageId: "m-1" }, "incomplete_claims:taskId"],
    [{ taskId: "t-1", messageId: null }, "incomplete_claims:messageId"],
  ])("rejects the empty binding claim in %j", (binding, reason) => {
    expect(verify(binding, { messageId: "", taskId: "" })).toEqual({ ok: false, reason });
  });

  // Checked in the order the claims always were: nonce, then the binding, then
  // agentDid and messageHash — so a legacy proof fails for the same reason it
  // failed before.
  it("checks completeness in the order it always did", () => {
    expect(verifyExactly({ taskId: "", agentDid: "", messageHash: "", nonce: "n" }).reason).toBe(
      "incomplete_claims:taskId",
    );
  });

  // A claim is a non-empty STRING. JS reads {} and [] as truthy where Python
  // does not, so "non-empty" alone let an object nonce through here and not
  // in pip — in the one module the two SDKs must decide identically. Python
  // had the mirror hole: {"a": 1} is truthy there.
  it.each(
    ["nonce", "taskId", "messageId", "agentDid", "messageHash"].flatMap((field) =>
      [{}, { a: 1 }, [], ["x"], 5, 0, true, null].map((value) => [field, value] as const),
    ),
  )("rejects a non-string %s (%j)", (field, value) => {
    const claims: Record<string, unknown> = {
      ...BASE_CLAIMS,
      messageId: "m-1",
      taskId: "t-1",
      [field]: value,
    };
    expect(verifyExactly(claims, { messageId: "m-1", taskId: "t-1" })).toEqual({
      ok: false,
      reason: `incomplete_claims:${field}`,
    });
  });

  it.each(["nonce", "agentDid", "messageHash"])("still requires %s", (field) => {
    const claims: Record<string, unknown> = { ...BASE_CLAIMS, messageId: "m-1" };
    delete claims[field];
    expect(verifyExactly(claims, { messageId: "m-1" })).toEqual({
      ok: false,
      reason: `incomplete_claims:${field}`,
    });
  });
});

// --- hashContent -------------------------------------------------------------

describe("hashContent", () => {
  it("is sha256-prefixed hex over utf-8", () => {
    expect(hashContent(VEC.message)).toBe(VEC.invocationProof.claims["messageHash"]);
  });
});

// --- Gjallar's key rotation (../../tests/vectors/issuer_keys.json) -----------
//
// Mirrors the rotation section of ../tests/test_signature_verify.py: every
// Ed25519 key in Gjallar's did.json is trusted, and a proof that fails for a
// key reason makes the SDK re-fetch did.json, at most once per 30 s per issuer.

const KEYS = JSON.parse(
  readFileSync(new URL("../../tests/vectors/issuer_keys.json", import.meta.url), "utf-8"),
) as {
  max_issuer_keys: number;
  refresh_min_interval_s: number;
  refresh_reasons: string[];
  message: string;
  task_id: string;
  agent_did: string;
  extraction: { name: string; did_document: Record<string, unknown>; keys_b64: string[] }[];
  no_key: { did_document: Record<string, unknown>; error: string };
  verification: {
    name: string;
    trusted_keys_b64: string[];
    invocationProof: Record<string, unknown>;
    reason: string | null;
  }[];
};
const ROTATION_DOC = KEYS.extraction[0]!.did_document;

const PKCS8_ED25519_PREFIX = Buffer.from("302e020100300506032b657004220420", "hex");

function seedKey(start: number): KeyObject {
  return createPrivateKey({
    key: Buffer.concat([PKCS8_ED25519_PREFIX, range(32, start)]),
    format: "der",
    type: "pkcs8",
  });
}

function rawPublic(privateKey: KeyObject): Buffer {
  const der = createPublicKey(privateKey).export({ format: "der", type: "spki" });
  return Buffer.from(der.subarray(der.length - 32));
}

const OLD = seedKey(0); // the issuer key in invocation_proof.json
const NEW = seedKey(32);
const OLD_PUB = rawPublic(OLD);
const NEW_PUB = rawPublic(NEW);

function keyProof(privateKey: KeyObject, nonce: string, embed?: Buffer): Record<string, unknown> {
  const claims = {
    nonce,
    taskId: KEYS.task_id,
    agentDid: KEYS.agent_did,
    messageHash: hashContent(KEYS.message),
  };
  const proof: Record<string, unknown> = {
    claims,
    proofValue: Buffer.from(cryptoSign(null, jcsCanonical(claims), privateKey)).toString("base64url"),
  };
  if (embed !== undefined) proof["publicKeyBase64"] = embed.toString("base64url");
  return proof;
}

function keysDoc(...keys: Buffer[]): Record<string, unknown> {
  return {
    verificationMethod: keys.map((k) => ({
      type: "Ed25519VerificationKey2020",
      publicKeyMultibase: "u" + k.toString("base64url"),
    })),
  };
}

/** A did.json fetch that counts its calls and serves `doc`, or throws. */
function countingFetch(doc: Record<string, unknown> | null): { calls: number; fetchImpl: () => unknown } {
  const counter = {
    calls: 0,
    fetchImpl: (): unknown => {
      counter.calls += 1;
      if (doc === null) throw new Error("issuer down");
      return doc;
    },
  };
  return counter;
}

const asHex = (keys: readonly Uint8Array[]): string[] => keys.map((k) => Buffer.from(k).toString("hex"));

describe("issuer key rotation: the vector", () => {
  it("pins the rotation constants", () => {
    expect(MAX_ISSUER_KEYS).toBe(KEYS.max_issuer_keys);
    expect(ISSUER_REFRESH_MIN_INTERVAL_S).toBe(KEYS.refresh_min_interval_s);
    expect([...REFRESH_REASONS].sort()).toEqual([...KEYS.refresh_reasons].sort());
  });

  it.each(KEYS.extraction.map((c) => [c.name, c] as const))(
    "extracts every Ed25519 key in document order: %s",
    (_name, c) => {
      const expected = c.keys_b64.map((k) => Buffer.from(k, "base64url").toString("hex"));
      expect(asHex(extractEd25519KeysFromDid(c.did_document))).toEqual(expected);
      // The single-key helper keeps returning the first.
      expect(extractEd25519KeyFromDid(c.did_document).toString("hex")).toBe(expected[0]);
    },
  );

  it("refuses a document with no Ed25519 key in both helpers", () => {
    expect(() => extractEd25519KeysFromDid(KEYS.no_key.did_document)).toThrow(KEYS.no_key.error);
    expect(() => extractEd25519KeyFromDid(KEYS.no_key.did_document)).toThrow(KEYS.no_key.error);
  });

  it.each(KEYS.verification.map((c) => [c.name, c] as const))(
    "verifies a proof against the trusted keys: %s",
    (_name, c) => {
      const res = verifyInvocationProof(c.invocationProof, {
        message: KEYS.message,
        taskId: KEYS.task_id,
        agentDid: KEYS.agent_did,
        resolvedKeys: c.trusted_keys_b64.map((k) => Buffer.from(k, "base64url")),
        seenNonces: new Set<string>(),
      });
      expect(res.reason).toBe(c.reason);
      expect(res.ok).toBe(c.reason === null);
    },
  );

  it("still verifies the golden proof against the rotation keys", () => {
    const res = verifyInvocationProof(VEC.invocationProof, {
      message: VEC.message,
      taskId: VEC.task_id,
      agentDid: VEC.agent_did,
      resolvedKeys: extractEd25519KeysFromDid(ROTATION_DOC),
      seenNonces: new Set<string>(),
    });
    expect(res).toEqual({ ok: true, reason: null });
  });

  it("treats verifying without any key as a programming error", () => {
    expect(() =>
      verifyInvocationProof(VEC.invocationProof, {
        message: VEC.message,
        taskId: VEC.task_id,
        agentDid: VEC.agent_did,
        seenNonces: new Set<string>(),
      }),
    ).toThrow(TypeError);
  });
});

describe("issuer key rotation: resolve, prime and refresh", () => {
  // Module-level caches persist across tests: every test uses a UNIQUE issuer.

  it("resolves every key, and the single-key seam the first", async () => {
    const f = countingFetch(ROTATION_DOC);
    const issuer = "did:web:rotation-resolve.example.com";
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl: f.fetchImpl }))).toEqual(asHex([OLD_PUB, NEW_PUB]));
    expect((await resolveIssuerKey(issuer, { fetchImpl: f.fetchImpl })).equals(OLD_PUB)).toBe(true);
    expect(f.calls).toBe(1);
  });

  it("resolves primed keys without a fetch", async () => {
    const issuer = "did:web:rotation-primed.example.com";
    primeIssuerKeys(issuer, [OLD_PUB, NEW_PUB]);
    const f = countingFetch(null);
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl: f.fetchImpl }))).toEqual(asHex([OLD_PUB, NEW_PUB]));
    expect((await resolveIssuerKey(issuer, { fetchImpl: f.fetchImpl })).equals(OLD_PUB)).toBe(true);
    expect(f.calls).toBe(0);
  });

  it.each([
    ["none", [], RangeError],
    ["short", [Buffer.alloc(31)], RangeError],
    ["too many", Array.from({ length: 9 }, () => Buffer.alloc(32)), RangeError],
    ["not bytes", ["not bytes"], TypeError],
  ] as const)("refuses to prime keys that could never verify: %s", (_name, keys, error) => {
    expect(() =>
      primeIssuerKeys("did:web:rotation-bad-prime.example.com", keys as unknown as Uint8Array[]),
    ).toThrow(error);
  });

  it("fetches the new keys once the interval has passed", async () => {
    let t = 0;
    const clock = (): number => t;
    const issuer = "did:web:rotation-refresh.example.com";
    primeIssuerKeys(issuer, [OLD_PUB], { clock });
    const f = countingFetch(ROTATION_DOC);
    t = 29;
    expect(asHex(await refreshIssuerKeys(issuer, { fetchImpl: f.fetchImpl, clock }))).toEqual(asHex([OLD_PUB]));
    expect(f.calls).toBe(0);
    t = 30;
    expect(asHex(await refreshIssuerKeys(issuer, { fetchImpl: f.fetchImpl, clock }))).toEqual(
      asHex([OLD_PUB, NEW_PUB]),
    );
    expect(f.calls).toBe(1);
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl: f.fetchImpl, clock }))).toEqual(
      asHex([OLD_PUB, NEW_PUB]),
    );
    expect(f.calls).toBe(1);
  });

  it("answers a second refresh within the interval from the cache, with no fetch", async () => {
    let t = 0;
    const clock = (): number => t;
    const issuer = "did:web:rotation-no-pileup.example.com";
    const f = countingFetch(keysDoc(OLD_PUB));
    await resolveIssuerKeys(issuer, { fetchImpl: f.fetchImpl, clock });
    t = 100;
    await refreshIssuerKeys(issuer, { fetchImpl: f.fetchImpl, clock });
    expect(f.calls).toBe(2);
    t = 129;
    expect(asHex(await refreshIssuerKeys(issuer, { fetchImpl: f.fetchImpl, clock }))).toEqual(asHex([OLD_PUB]));
    expect(f.calls).toBe(2);
  });

  it("keeps the old keys when a refresh fails, and leaves the negative cache alone", async () => {
    const DID_TTL_S = 3600; // how long signing.ts trusts fetched or primed keys
    let t = 0;
    const clock = (): number => t;
    const issuer = "did:web:rotation-failed-refresh.example.com";
    primeIssuerKeys(issuer, [OLD_PUB], { clock });
    const down = countingFetch(null);
    // Just before the primed keys expire, so a negative-cache entry written
    // here would still be fresh when the next resolve has to fetch.
    t = DID_TTL_S - 10;
    expect(asHex(await refreshIssuerKeys(issuer, { fetchImpl: down.fetchImpl, clock }))).toEqual(asHex([OLD_PUB]));
    expect(down.calls).toBe(1);
    // Still trusted: resolving needs no fetch and does not throw.
    t = DID_TTL_S - 9;
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl: down.fetchImpl, clock }))).toEqual(asHex([OLD_PUB]));
    // The failed attempt counts toward the interval too.
    t = DID_TTL_S - 5;
    await refreshIssuerKeys(issuer, { fetchImpl: down.fetchImpl, clock });
    expect(down.calls).toBe(1);
    // Not negative-cached: once the keys expire, resolving fetches again.
    const up = countingFetch(ROTATION_DOC);
    t = DID_TTL_S + 1;
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl: up.fetchImpl, clock }))).toEqual(
      asHex([OLD_PUB, NEW_PUB]),
    );
    expect(up.calls).toBe(1);
  });

  it("collapses concurrent refreshes into one fetch, and none waits for it", async () => {
    let t = 0;
    const clock = (): number => t;
    const issuer = "did:web:rotation-concurrent.example.com";
    primeIssuerKeys(issuer, [OLD_PUB], { clock });
    t = 100;
    let calls = 0;
    let release: (() => void) | undefined;
    const fetchImpl = (): Promise<unknown> => {
      calls += 1;
      return new Promise<unknown>((resolve) => {
        release = () => resolve(ROTATION_DOC);
      });
    };
    const first = refreshIssuerKeys(issuer, { fetchImpl, clock });
    // While that refresh is in flight, others answer at once from the keys
    // already trusted: no second fetch, and no waiting for the first.
    const during = Array.from({ length: 5 }, () => refreshIssuerKeys(issuer, { fetchImpl, clock }));
    let settled = 0;
    for (const p of during) void p.then(() => (settled += 1));
    await new Promise((resolve) => setImmediate(resolve));
    expect(settled).toBe(5);
    release!();
    for (const r of await Promise.all(during)) expect(asHex(r)).toEqual(asHex([OLD_PUB]));
    expect(asHex(await first)).toEqual(asHex([OLD_PUB, NEW_PUB]));
    expect(calls).toBe(1);
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl, clock }))).toEqual(asHex([OLD_PUB, NEW_PUB]));
  });

  it("never refreshes an issuer the cache does not hold", async () => {
    const f = countingFetch(ROTATION_DOC);
    expect(await refreshIssuerKeys("did:web:rotation-unknown.example.com", { fetchImpl: f.fetchImpl })).toEqual([]);
    expect(f.calls).toBe(0);
  });
});

function keyMethod(raw: Buffer, id: string): Record<string, unknown> {
  return { id, type: "Ed25519VerificationKey2020", publicKeyMultibase: "u" + raw.toString("base64url") };
}

// Key entries an issuer could publish by mistake. Each is skipped, so the keys
// beside it stay trusted; the same entries are in test_signature_verify.py.
const UNUSABLE: Record<string, Record<string, unknown>> = {
  "a 31-byte key": {
    id: "did:web:gjallarai.com#key-bad",
    type: "Ed25519VerificationKey2020",
    publicKeyBase64: Buffer.alloc(31).toString("base64url"),
  },
  "a key that is not base58": {
    id: "did:web:gjallarai.com#key-bad",
    type: "Ed25519VerificationKey2020",
    publicKeyMultibase: "z!!!notbase58",
  },
  "a JWK whose x is not a string": {
    id: "did:web:gjallarai.com#key-bad",
    publicKeyJwk: { kty: "OKP", crv: "Ed25519", x: 123 },
  },
};
const UNUSABLE_CASES = Object.entries(UNUSABLE);

const THIRD_PUB_B64 = Buffer.from(Array.from({ length: 32 }, (_, i) => i + 1)).toString("base64url");

// Entries of the wrong JSON shape. None is an Ed25519 verification method, so
// each is passed over without a warning and never trusted, in both SDKs; the
// same entries are in test_signature_verify.py.
const MALFORMED: Record<string, unknown> = {
  null: null,
  "a string": "junk",
  "a number": 7,
  "a list": ["Ed25519VerificationKey2020"],
  "a JWK that is a string": { type: "Ed25519VerificationKey2020", publicKeyJwk: "oops" },
  "a type that is an object": { type: { Ed25519: true }, publicKeyBase64: THIRD_PUB_B64 },
  "a type that is a list": { type: ["Ed25519VerificationKey2020"], publicKeyBase64: THIRD_PUB_B64 },
};
const MALFORMED_CASES = Object.entries(MALFORMED);

describe("issuer key rotation: an unusable key entry", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it.each(UNUSABLE_CASES)("is skipped and the others stay trusted: %s", (_name, bad) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const old = keyMethod(OLD_PUB, "did:web:gjallarai.com#key-1");
    const nu = keyMethod(NEW_PUB, "did:web:gjallarai.com#key-2");
    expect(asHex(extractEd25519KeysFromDid({ verificationMethod: [old, bad] }))).toEqual(asHex([OLD_PUB]));
    const after = { verificationMethod: [bad, nu] };
    expect(asHex(extractEd25519KeysFromDid(after))).toEqual(asHex([NEW_PUB]));
    expect(extractEd25519KeyFromDid(after).equals(NEW_PUB)).toBe(true);
  });

  it("warns with its id when it is skipped", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    extractEd25519KeysFromDid({ verificationMethod: [keyMethod(OLD_PUB, "k1"), UNUSABLE["a 31-byte key"]!] });
    expect(warn).toHaveBeenCalledTimes(1);
    expect(String(warn.mock.calls[0]![0])).toMatch(
      /^\[gjallar\] Skipping the Ed25519 key did:web:gjallarai\.com#key-bad in the DID document: /,
    );
  });

  it("refuses a document whose every key is unusable, with the first reason", () => {
    const doc = { verificationMethod: [UNUSABLE["a 31-byte key"]!, UNUSABLE["a key that is not base58"]!] };
    expect(() => extractEd25519KeysFromDid(doc)).toThrow("an Ed25519 public key is 32 bytes, not 31");
    expect(() => extractEd25519KeyFromDid(doc)).toThrow("an Ed25519 public key is 32 bytes, not 31");
  });

  it("refuses a JWK whose x is not a string with that reason", () => {
    const doc = { verificationMethod: [UNUSABLE["a JWK whose x is not a string"]!] };
    expect(() => extractEd25519KeysFromDid(doc)).toThrow(/^the publicKeyJwk x is not a string$/);
  });

  it.each(UNUSABLE_CASES)("does not stop the rest resolving: %s", async (name, bad) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const f = countingFetch({ verificationMethod: [keyMethod(OLD_PUB, "k1"), bad] });
    const issuer = `did:web:rotation-unusable-resolve-${name.replace(/\W+/g, "-")}.example.com`;
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl: f.fetchImpl }))).toEqual(asHex([OLD_PUB]));
  });
});

describe("issuer key rotation: an entry of the wrong shape", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it.each(MALFORMED_CASES)("is passed over silently: %s", (_name, bad) => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const old = keyMethod(OLD_PUB, "did:web:gjallarai.com#key-1");
    const nu = keyMethod(NEW_PUB, "did:web:gjallarai.com#key-2");
    expect(asHex(extractEd25519KeysFromDid({ verificationMethod: [old, bad] }))).toEqual(asHex([OLD_PUB]));
    expect(asHex(extractEd25519KeysFromDid({ verificationMethod: [bad, nu] }))).toEqual(asHex([NEW_PUB]));
    expect(warn).not.toHaveBeenCalled();
    expect(() => extractEd25519KeysFromDid({ verificationMethod: [bad] })).toThrow(
      "DID document has no Ed25519 verification method",
    );
  });

  it.each(MALFORMED_CASES)("does not stop the rest resolving: %s", async (name, bad) => {
    const f = countingFetch({ verificationMethod: [keyMethod(OLD_PUB, "k1"), bad] });
    const issuer = `did:web:rotation-malformed-resolve-${name.replace(/\W+/g, "-")}.example.com`;
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl: f.fetchImpl }))).toEqual(asHex([OLD_PUB]));
    expect(asHex(await resolveIssuerKeys(issuer, { fetchImpl: f.fetchImpl }))).toEqual(asHex([OLD_PUB]));
    expect(f.calls).toBe(1);
  });

  it.each([
    ["null", null],
    ["a list", []],
    ["a string", "junk"],
    ["methods as a string", { verificationMethod: "junk" }],
    ["methods as an object", { verificationMethod: { id: "k1" } }],
  ])("finds no Ed25519 key in a document of the wrong shape: %s", (_name, doc) => {
    expect(() => extractEd25519KeysFromDid(doc as unknown as Record<string, unknown>)).toThrow(
      "DID document has no Ed25519 verification method",
    );
  });
});

describe("issuer key rotation: the signature gate", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  /** Serve `doc` from the gate's default did.json fetch, counting the calls. */
  function stubDidFetch(doc: Record<string, unknown>): { calls: number } {
    const counter = { calls: 0 };
    vi.stubGlobal("fetch", async () => {
      counter.calls += 1;
      return new Response(JSON.stringify(doc), { status: 200 });
    });
    return counter;
  }

  function rotationGate(issuer: string, clock: () => number): SignatureGate {
    const cfg = new HarnessConfig({
      signatureMode: "strict",
      publicUrl: "https://bella.example.com",
      issuerDid: issuer,
    });
    return new SignatureGate(cfg, null, { clock });
  }

  function gateCtx(proof: Record<string, unknown>): GuardContext {
    return {
      message: KEYS.message,
      agentContext: { contextId: "ctx-1", taskId: KEYS.task_id },
      clientIp: "1.2.3.4",
      gjallarMeta: { invocationProof: proof },
      requestId: "r1",
    };
  }

  async function rejection(p: Promise<unknown>): Promise<HarnessReject> {
    try {
      await p;
    } catch (exc) {
      expect(exc).toBeInstanceOf(HarnessReject);
      return exc as HarnessReject;
    }
    throw new Error("expected HarnessReject, nothing was thrown");
  }

  it("accepts a proof by the new key after exactly one refresh", async () => {
    let t = 0;
    const clock = (): number => t;
    const issuer = "did:web:rotation-gate.example.com";
    primeIssuerKeys(issuer, [OLD_PUB], { clock });
    const fetched = stubDidFetch(ROTATION_DOC);
    const gate = rotationGate(issuer, clock);

    t = 100;
    expect(await gate.check(gateCtx(keyProof(NEW, "n-1")))).toBe(true);
    expect(fetched.calls).toBe(1);
    expect(await gate.check(gateCtx(keyProof(NEW, "n-2")))).toBe(true);
    expect(await gate.check(gateCtx(keyProof(OLD, "n-3")))).toBe(true);
    expect(fetched.calls).toBe(1);
  });

  it.each(UNUSABLE_CASES)(
    "fetches the new key although did.json also lists an unusable one: %s",
    async (name, bad) => {
      vi.spyOn(console, "warn").mockImplementation(() => {});
      let t = 0;
      const clock = (): number => t;
      const issuer = `did:web:rotation-gate-unusable-${name.replace(/\W+/g, "-")}.example.com`;
      const served = { doc: { verificationMethod: [keyMethod(OLD_PUB, "k1"), bad] } as Record<string, unknown> };
      const fetched = { calls: 0 };
      vi.stubGlobal("fetch", async () => {
        fetched.calls += 1;
        return new Response(JSON.stringify(served.doc), { status: 200 });
      });
      const gate = rotationGate(issuer, clock);

      expect(await gate.check(gateCtx(keyProof(OLD, "u-1")))).toBe(true);
      expect(fetched.calls).toBe(1);
      served.doc = ROTATION_DOC;
      t = 100;
      expect(await gate.check(gateCtx(keyProof(NEW, "u-2")))).toBe(true);
      expect(fetched.calls).toBe(2);
    },
  );

  it("refreshes once for a forged proof and still refuses it", async () => {
    let t = 0;
    const clock = (): number => t;
    const issuer = "did:web:rotation-gate-forged.example.com";
    primeIssuerKeys(issuer, [OLD_PUB], { clock });
    const fetched = stubDidFetch(keysDoc(OLD_PUB));
    const gate = rotationGate(issuer, clock);
    const forger = seedKey(64);

    t = 100;
    const first = await rejection(gate.check(gateCtx(keyProof(forger, "f-1"))));
    expect([first.httpStatus, first.reason]).toEqual([401, "invalid_signature"]);
    const second = await rejection(gate.check(gateCtx(keyProof(forger, "f-2", rawPublic(forger)))));
    expect(second.reason).toBe("untrusted_issuer_key");
    expect(fetched.calls).toBe(1);
  });

  it("never refreshes for a proof refused for another reason", async () => {
    let t = 0;
    const clock = (): number => t;
    const issuer = "did:web:rotation-gate-replay.example.com";
    primeIssuerKeys(issuer, [OLD_PUB], { clock });
    const fetched = stubDidFetch(ROTATION_DOC);
    const gate = rotationGate(issuer, clock);

    t = 100;
    const proof = keyProof(OLD, "r-1");
    expect(await gate.check(gateCtx(proof))).toBe(true);
    const replay = await rejection(gate.check(gateCtx(proof)));
    expect(replay.reason).toContain("replay");
    expect(fetched.calls).toBe(0);
  });

  it("trusts an injected resolver's key as the whole truth and never refreshes it", async () => {
    const fetched = stubDidFetch(ROTATION_DOC);
    const gate = new SignatureGate(
      new HarnessConfig({ signatureMode: "strict", publicUrl: "https://bella.example.com" }),
      null,
      { resolveIssuerKey: async () => OLD_PUB },
    );
    const e = await rejection(gate.check(gateCtx(keyProof(NEW, "i-1"))));
    expect(e.reason).toBe("invalid_signature");
    expect(fetched.calls).toBe(0);
  });
});
