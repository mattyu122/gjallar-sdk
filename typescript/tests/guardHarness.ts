/**
 * Fixtures for tests/guard.test.ts: Gjallar's test key (it signs invocation
 * proofs and consent receipts), an agent behind the real server, a stand-in
 * for the redeem endpoint, and a hotel booking tool. Not a test file itself
 * (vitest runs only *.test.ts).
 */

import { generateKeyPairSync, randomUUID, sign as cryptoSign } from "node:crypto";
import { once } from "node:events";
import * as http from "node:http";
import type { AddressInfo } from "node:net";
import { vi } from "vitest";

import type { GjallarAgent } from "../src/agent.js";
import { consentField, proposalAct, validateProposal } from "../src/consent.js";
import { guardedTool, idempotencyKey } from "../src/guard.js";
import { HarnessConfig } from "../src/harness/config.js";
import type { SignatureMode } from "../src/harness/config.js";
import { composePipeline } from "../src/harness/pipeline.js";
import { createGjallarApp } from "../src/server.js";
import { buildAgent } from "../src/simple.js";
import { hashContent, jcsCanonical } from "../src/signing.js";

export const PUBLIC_URL = "https://hotel.example.com";
export const AGENT_DID = "did:web:hotel.example.com";
export const ISSUER_DID = "did:web:gjallarai.com";
export const TASK = "task-guard-1";

export const CALL = {
  hotelId: "h_123",
  checkIn: "2026-10-07",
  nights: 2,
  amountMinor: 90000,
  currency: "HKD",
  hotelName: "Hotel A",
};

export const EXPECTED_PROPOSAL = {
  v: 1,
  action: "pay",
  tool: "book_hotel",
  params: { hotelId: "h_123", checkIn: "2026-10-07", nights: 2 },
  amount: { minor: 90000, currency: "HKD" },
  counterparty: "Hotel A",
  reversible: false,
};
export const ACT = proposalAct(validateProposal(EXPECTED_PROPOSAL));
export const FIELD = consentField(ACT);

/** Gjallar's key: signs invocation proofs and consent receipts. */
export function network() {
  const { publicKey, privateKey } = generateKeyPairSync("ed25519");
  const der = publicKey.export({ format: "der", type: "spki" });
  const rawPub = Buffer.from(der.subarray(der.length - 32));
  const proof = (text: string, taskId: string) => {
    const claims = { nonce: randomUUID(), taskId, agentDid: AGENT_DID, messageHash: hashContent(text) };
    return { claims, proofValue: Buffer.from(cryptoSign(null, jcsCanonical(claims), privateKey)).toString("base64url") };
  };
  const receipt = (over: Record<string, unknown> & { rdm: string }) => {
    const now = Math.floor(Date.now() / 1000);
    const claims = {
      typ: "gjallar-consent/v1",
      iss: ISSUER_DID,
      aud: AGENT_DID,
      sub: "11111111-2222-4333-8444-555555555555",
      taskId: TASK,
      act: ACT,
      tool: "book_hotel",
      jti: randomUUID(),
      iat: now,
      exp: now + 180,
      ...over,
    };
    const bytes = jcsCanonical(claims);
    const compact = `${bytes.toString("base64url")}.${Buffer.from(cryptoSign(null, bytes, privateKey)).toString("base64url")}`;
    return { compact, jti: claims.jti as string };
  };
  return { rawPub, proof, receipt };
}

export type Net = ReturnType<typeof network>;

export function agentFor(
  net: Net,
  handler: (message: string) => unknown,
  opts: { signatureMode?: SignatureMode; publicUrl?: string | null } = {},
): GjallarAgent {
  const publicUrl = opts.publicUrl === undefined ? PUBLIC_URL : opts.publicUrl;
  const agent = buildAgent({ name: "Hotel", ...(publicUrl ? { publicUrl } : {}), handler });
  const cfg = new HarnessConfig({
    publicUrl,
    autoRecall: false,
    ...(opts.signatureMode ? { signatureMode: opts.signatureMode } : {}),
  });
  vi.spyOn(agent, "pipeline").mockResolvedValue(
    composePipeline(agent, cfg, { resolveIssuerKey: async () => net.rawPub }),
  );
  return agent;
}

export async function withServer(agent: GjallarAgent, fn: (base: string) => Promise<void>): Promise<void> {
  const server = createGjallarApp(agent).listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    await fn(`http://127.0.0.1:${port}`);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

/** A stand-in for Gjallar's redeem endpoint, answering `statuses` in turn
 * (the last one from then on). */
export async function withRedeem(
  statuses: string | readonly string[],
  fn: (url: string, bodies: unknown[]) => Promise<void>,
  opts: { delayMs?: number; onRedeem?: () => void } = {},
): Promise<void> {
  const bodies: unknown[] = [];
  const answers = typeof statuses === "string" ? [statuses] : statuses;
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (c: Buffer) => (body += c.toString()));
    req.on("end", () => {
      bodies.push(JSON.parse(body));
      opts.onRedeem?.();
      const status = answers[Math.min(bodies.length, answers.length) - 1]!;
      setTimeout(() => {
        res.writeHead(status === "invalid" ? 400 : 200, { "content-type": "application/json" });
        res.end(JSON.stringify({ status }));
      }, opts.delayMs ?? 0);
    });
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    await fn(`http://127.0.0.1:${port}/api/v1/consent/redeem`, bodies);
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

export async function send(
  net: Net,
  base: string,
  text: string,
  opts: { gjallar?: Record<string, unknown>; signed?: boolean; taskId?: string } = {},
) {
  const taskId = opts.taskId ?? TASK;
  const gjallar = {
    ...(opts.signed === false ? {} : { invocationProof: net.proof(text, taskId) }),
    ...opts.gjallar,
  };
  const body = {
    jsonrpc: "2.0",
    id: "g1",
    method: "message/send",
    params: {
      message: { messageId: "m1", role: "ROLE_USER", parts: [{ text, mediaType: "text/plain" }], taskId },
      ...(Object.keys(gjallar).length ? { metadata: { gjallar } } : {}),
    },
  };
  const resp = await fetch(`${base}/a2a`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return { status: resp.status, json: (await resp.json()) as Record<string, any> };
}

/** A hotel booking tool, and what each call of it saw. */
export function bookTool() {
  const runs: Array<{ args: Record<string, unknown>; key: string | undefined }> = [];
  const book = guardedTool(
    {
      name: "book_hotel",
      effect: "pay",
      requires: { hotelId: "Which hotel?", checkIn: "What check-in date (YYYY-MM-DD)?" },
      amount: ["amountMinor", "currency"],
      counterparty: "hotelName",
      reversible: false,
    },
    async (args) => {
      runs.push({ args, key: idempotencyKey() });
      return "Booked.";
    },
  );
  return { book, runs };
}

/** An agent whose "model" calls `book` once with `args`, recording the result. */
export function bookingAgent(net: Net, args: Record<string, unknown>, opts: Parameters<typeof agentFor>[2] = {}) {
  const { book, runs } = bookTool();
  const results: unknown[] = [];
  const agent = agentFor(
    net,
    async () => {
      results.push(await book(args));
      return "I have handled your booking request.";
    },
    opts,
  );
  return { agent, runs, results };
}

export const needsOf = (json: Record<string, any>) => json["result"]["metadata"]?.["gjallar"]?.["needs"];
export const stateOf = (json: Record<string, any>) => json["result"]["status"]["state"];

export const CONFIRM_NEED = {
  field: FIELD,
  kind: "confirm",
  options: ["Approve", "Decline"],
  required: true,
  allow_free_text: false,
  proposal: EXPECTED_PROPOSAL,
};
