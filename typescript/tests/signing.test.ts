/**
 * invocationProof verification — mirrors ../tests/test_signature_verify.py
 * (Tasks 13–15 + the resolver caching/single-flight behaviors). The gate-level
 * (server-integration) assertions from the Python suite live in
 * tests/harness.test.ts against SignatureGate directly.
 */

import { readFileSync } from "node:fs";
import { generateKeyPairSync, sign as cryptoSign } from "node:crypto";
import { describe, expect, it } from "vitest";

import {
  didWebFromUrl,
  didWebToUrl,
  extractEd25519KeyFromDid,
  hashContent,
  jcsCanonical,
  resolveIssuerKey,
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

// --- hashContent -------------------------------------------------------------

describe("hashContent", () => {
  it("is sha256-prefixed hex over utf-8", () => {
    expect(hashContent(VEC.message)).toBe(VEC.invocationProof.claims["messageHash"]);
  });
});
