/**
 * The cross-language crypto gate: this suite loads the SAME golden vector the
 * Python SDK pins (../tests/vectors/invocation_proof.json — signed by the real
 * gjallar-api signer) and must fully verify it. If this file fails, the npm
 * SDK is NOT wire-compatible with Python-signed invocations.
 */

import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  extractEd25519KeyFromDid,
  hashContent,
  jcsCanonical,
  verifyInvocationProof,
} from "../src/signing.js";
import { NonceCache } from "../src/harness/signature.js";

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

describe("golden vector: invocation_proof.json", () => {
  it("extracts the issuer key from the embedded DID document (z-base58btc + multicodec strip)", () => {
    const key = extractEd25519KeyFromDid(VEC.did_document);
    expect(key.length).toBe(32);
    expect(key.toString("base64url")).toBe(VEC.issuer_public_key_b64);
  });

  it("hashes the golden message to the signed messageHash claim", () => {
    expect(hashContent(VEC.message)).toBe(VEC.invocationProof.claims["messageHash"]);
  });

  it("canonicalizes the golden claims deterministically (sorted keys, no whitespace)", () => {
    const bytes = jcsCanonical(VEC.invocationProof.claims);
    const keys = Object.keys(JSON.parse(bytes.toString("utf-8")) as Record<string, unknown>);
    expect(keys).toEqual([...keys].sort());
    expect(bytes.toString("utf-8")).not.toContain(" ");
  });

  it("fully verifies the Python-signed proof (the cross-language gate)", () => {
    const res = verifyInvocationProof(VEC.invocationProof, {
      message: VEC.message,
      taskId: VEC.task_id,
      agentDid: VEC.agent_did,
      resolvedKey: extractEd25519KeyFromDid(VEC.did_document),
      seenNonces: new Set<string>(),
    });
    expect(res.reason).toBeNull();
    expect(res.ok).toBe(true);
  });

  it("verifies through the production NonceCache and rejects the replay", () => {
    const nonces = new NonceCache({ ttlS: 300 });
    const verify = () =>
      verifyInvocationProof(VEC.invocationProof, {
        message: VEC.message,
        taskId: VEC.task_id,
        agentDid: VEC.agent_did,
        resolvedKey: extractEd25519KeyFromDid(VEC.did_document),
        seenNonces: nonces,
      });
    expect(verify().ok).toBe(true);
    const replay = verify();
    expect(replay.ok).toBe(false);
    expect(replay.reason ?? "").toContain("replay");
  });

  it("rejects the golden proof when any binding is tampered", () => {
    const base = {
      message: VEC.message,
      taskId: VEC.task_id,
      agentDid: VEC.agent_did,
      resolvedKey: extractEd25519KeyFromDid(VEC.did_document),
    };
    const wrongMessage = verifyInvocationProof(VEC.invocationProof, {
      ...base,
      message: "different message",
      seenNonces: new Set<string>(),
    });
    expect(wrongMessage.ok).toBe(false);
    const wrongTask = verifyInvocationProof(VEC.invocationProof, {
      ...base,
      taskId: "task-zzz",
      seenNonces: new Set<string>(),
    });
    expect(wrongTask.ok).toBe(false);
    const wrongAgent = verifyInvocationProof(VEC.invocationProof, {
      ...base,
      agentDid: "did:web:attacker.example.com",
      seenNonces: new Set<string>(),
    });
    expect(wrongAgent.ok).toBe(false);
  });

  it("rejects a tampered proofValue against the canonical key", () => {
    const proofValue = String(VEC.invocationProof["proofValue"]);
    // Flip the first character of the signature (keeping valid base64url).
    const flipped = (proofValue[0] === "A" ? "B" : "A") + proofValue.slice(1);
    const res = verifyInvocationProof(
      { ...VEC.invocationProof, proofValue: flipped },
      {
        message: VEC.message,
        taskId: VEC.task_id,
        agentDid: VEC.agent_did,
        resolvedKey: extractEd25519KeyFromDid(VEC.did_document),
        seenNonces: new Set<string>(),
      },
    );
    expect(res.ok).toBe(false);
    expect(res.reason).toBe("invalid_signature");
  });
});
