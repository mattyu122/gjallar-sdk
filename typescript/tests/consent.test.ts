/**
 * Consent receipts: the proposal an agent shows for approval, its hash, and
 * the single-use receipt Gjallar signs for it. Reads the shared vector the
 * Python SDK and the api pin (../tests/vectors/consent_receipt.json), so the
 * three implementations agree byte for byte.
 */

import { createPrivateKey, generateKeyPairSync, sign as cryptoSign } from "node:crypto";
import { once } from "node:events";
import { readFileSync } from "node:fs";
import * as http from "node:http";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ProposalError,
  REDEEM_STATUSES,
  consentField,
  proposalAct,
  proposalCanonical,
  redeemReceipt,
  validateProposal,
  verifyReceipt,
} from "../src/consent.js";
import type { VerifyReceiptOptions } from "../src/consent.js";
import { Need, needInput } from "../src/needs.js";
import { jcsCanonical } from "../src/signing.js";

const VEC = JSON.parse(
  readFileSync(new URL("../../tests/vectors/consent_receipt.json", import.meta.url), "utf-8"),
) as {
  issuer_seed_hex: string;
  issuer_public_key_b64url: string;
  proposal: Record<string, any>;
  proposal_canonical: string;
  act: string;
  field: string;
  claims: Record<string, any>;
  receipt: string;
  verify_at: number;
};

const ISSUER_KEY = Buffer.from(VEC.issuer_public_key_b64url, "base64url");

const vectorOptions = (over: Partial<VerifyReceiptOptions> = {}): VerifyReceiptOptions => ({
  issuerKey: ISSUER_KEY,
  issuerDid: VEC.claims["iss"],
  agentDid: VEC.claims["aud"],
  taskId: VEC.claims["taskId"],
  now: VEC.verify_at,
  ...over,
});

const clone = <T>(v: T): T => JSON.parse(JSON.stringify(v)) as T;

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the shared vector", () => {
  it("canonicalises the proposal byte for byte", () => {
    expect(proposalCanonical(validateProposal(VEC.proposal))).toBe(VEC.proposal_canonical);
  });

  it("hashes it to the vector's act and derives its field", () => {
    const act = proposalAct(validateProposal(VEC.proposal));
    expect(act).toBe(VEC.act);
    expect(consentField(act)).toBe(VEC.field);
  });

  it("the receipt's claim part is the canonical claims", () => {
    const [claimPart] = VEC.receipt.split(".");
    expect(Buffer.from(claimPart!, "base64url").toString("ascii")).toBe(
      jcsCanonical(VEC.claims).toString("ascii"),
    );
  });

  it("the public key is the seed's, and signing reproduces the receipt", () => {
    const pkcs8 = Buffer.concat([
      Buffer.from("302e020100300506032b657004220420", "hex"),
      Buffer.from(VEC.issuer_seed_hex, "hex"),
    ]);
    const privateKey = createPrivateKey({ key: pkcs8, format: "der", type: "pkcs8" });
    const signature = cryptoSign(null, jcsCanonical(VEC.claims), privateKey);
    const [claimPart, sigPart] = VEC.receipt.split(".");
    expect(Buffer.from(signature).toString("base64url")).toBe(sigPart);
    expect(jcsCanonical(VEC.claims).toString("base64url")).toBe(claimPart);
  });

  it("the receipt verifies at verify_at with the vector key", () => {
    const result = verifyReceipt({ receipt: VEC.receipt, proposal: VEC.proposal }, vectorOptions());
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.receipt).toMatchObject({
      compact: VEC.receipt,
      jti: VEC.claims["jti"],
      tool: "book_hotel",
      act: VEC.act,
      rdm: VEC.claims["rdm"],
      taskId: VEC.claims["taskId"],
      exp: VEC.claims["exp"],
    });
    expect(result.receipt.proposal).toEqual(VEC.proposal);
  });

  it("verifies a receipt signed by any trusted key (Gjallar's did.json during a rotation)", () => {
    const { publicKey, privateKey } = generateKeyPairSync("ed25519");
    const der = publicKey.export({ format: "der", type: "spki" });
    const rotated = Buffer.from(der.subarray(der.length - 32));
    const body = jcsCanonical(VEC.claims);
    const receipt = `${body.toString("base64url")}.${Buffer.from(cryptoSign(null, body, privateKey)).toString("base64url")}`;
    const verify = (over: Partial<VerifyReceiptOptions>) => {
      const result = verifyReceipt({ receipt, proposal: VEC.proposal }, vectorOptions(over));
      return result.ok ? "ok" : result.reason;
    };
    expect(verify({ issuerKeys: [rotated] })).toBe("ok");
    expect(verify({ issuerKey: undefined, issuerKeys: [ISSUER_KEY, rotated] })).toBe("ok");
    expect(verify({})).toBe("bad_signature");
  });
});

describe("receipt verification refuses", () => {
  const reasonOf = (receipt: unknown, proposal: unknown, over: Partial<VerifyReceiptOptions> = {}) => {
    const result = verifyReceipt({ receipt, proposal }, vectorOptions(over));
    return result.ok ? "ok" : result.reason;
  };

  it("a tampered claim part", () => {
    const [claimPart, sigPart] = VEC.receipt.split(".");
    const claims = { ...VEC.claims, exp: VEC.claims["exp"] + 1000 };
    const forged = `${jcsCanonical(claims).toString("base64url")}.${sigPart}`;
    expect(claimPart).not.toBe(jcsCanonical(claims).toString("base64url"));
    expect(reasonOf(forged, VEC.proposal)).toBe("bad_signature");
  });

  it("a tampered signature, and the wrong key", () => {
    const [claimPart, sigPart] = VEC.receipt.split(".");
    const sig = Buffer.from(sigPart!, "base64url");
    sig[0] = sig[0]! ^ 1;
    expect(reasonOf(`${claimPart}.${sig.toString("base64url")}`, VEC.proposal)).toBe("bad_signature");
    const other = generateKeyPairSync("ed25519").publicKey.export({ format: "der", type: "spki" });
    expect(reasonOf(VEC.receipt, VEC.proposal, { issuerKey: Buffer.from(other.subarray(other.length - 32)) })).toBe(
      "bad_signature",
    );
    expect(reasonOf(`${claimPart}.${sigPart!.slice(0, 10)}`, VEC.proposal)).toBe("bad_signature");
    expect(reasonOf(VEC.receipt, VEC.proposal, { issuerKey: ISSUER_KEY.subarray(0, 31) })).toBe("bad_issuer_key");
  });

  it("a receipt when no trusted key is given", () => {
    expect(reasonOf(VEC.receipt, VEC.proposal, { issuerKey: undefined })).toBe("bad_issuer_key");
  });

  it("a receipt for another agent", () => {
    expect(reasonOf(VEC.receipt, VEC.proposal, { agentDid: "did:web:other.example.com" })).toBe("wrong_aud");
    expect(reasonOf(VEC.receipt, VEC.proposal, { agentDid: "" })).toBe("wrong_aud");
  });

  it("a receipt for another task", () => {
    expect(reasonOf(VEC.receipt, VEC.proposal, { taskId: "task-other" })).toBe("wrong_task");
  });

  it("an expired receipt, and one issued in the future", () => {
    expect(reasonOf(VEC.receipt, VEC.proposal, { now: VEC.claims["exp"] })).toBe("expired");
    expect(reasonOf(VEC.receipt, VEC.proposal, { now: VEC.claims["exp"] + 1 })).toBe("expired");
    expect(reasonOf(VEC.receipt, VEC.proposal, { now: VEC.claims["iat"] - 61 })).toBe("not_yet_valid");
    expect(reasonOf(VEC.receipt, VEC.proposal, { now: VEC.claims["iat"] - 60 })).toBe("ok");
  });

  it("another issuer", () => {
    expect(reasonOf(VEC.receipt, VEC.proposal, { issuerDid: "did:web:evil.example.com" })).toBe("wrong_iss");
  });

  it("a proposal that is not the approved one", () => {
    const changed = clone(VEC.proposal);
    changed.params.nights = 3;
    expect(reasonOf(VEC.receipt, changed)).toBe("act_mismatch");
  });

  it("an invalid proposal, or none", () => {
    const bad = clone(VEC.proposal);
    bad.params.nights = 2.5;
    expect(reasonOf(VEC.receipt, bad)).toBe("proposal_invalid");
    expect(reasonOf(VEC.receipt, null)).toBe("proposal_invalid");
  });

  it("malformed compact forms", () => {
    const [claimPart, sigPart] = VEC.receipt.split(".");
    for (const receipt of [
      "",
      claimPart!,
      `${claimPart}.${sigPart}.x`,
      `${claimPart}.`,
      `.${sigPart}`,
      `${claimPart}=.${sigPart}`,
      `${claimPart}.${sigPart}==`,
      `${claimPart}.${sigPart!.slice(0, 5)}`,
      `${claimPart}+.${sigPart}`,
    ]) {
      expect(reasonOf(receipt, VEC.proposal)).toBe("malformed");
    }
  });

  it("a consent block that is not one", () => {
    expect(reasonOf(42, VEC.proposal)).toBe("receipt_missing");
    expect(verifyReceipt("x", vectorOptions())).toEqual({ ok: false, reason: "consent_not_an_object" });
    expect(verifyReceipt([VEC.receipt], vectorOptions())).toEqual({ ok: false, reason: "consent_not_an_object" });
  });
});

/** Receipts signed here with a fresh key, for claims the vector does not cover. */
describe("receipt claims", () => {
  const { publicKey, privateKey } = generateKeyPairSync("ed25519");
  const der = publicKey.export({ format: "der", type: "spki" });
  const key = Buffer.from(der.subarray(der.length - 32));
  const signRaw = (bytes: Buffer) =>
    `${bytes.toString("base64url")}.${Buffer.from(cryptoSign(null, bytes, privateKey)).toString("base64url")}`;
  const sign = (claims: Record<string, unknown>) => signRaw(jcsCanonical(claims));
  const opts = (): VerifyReceiptOptions => vectorOptions({ issuerKey: key });
  const reasonOf = (receipt: string) => {
    const r = verifyReceipt({ receipt, proposal: VEC.proposal }, opts());
    return r.ok ? "ok" : r.reason;
  };

  it("verifies the bytes as received, never re-canonicalised", () => {
    const spaced = Buffer.from(JSON.stringify(VEC.claims, null, 2), "utf-8");
    expect(reasonOf(signRaw(spaced))).toBe("ok");
  });

  it("refuses another typ", () => {
    expect(reasonOf(sign({ ...VEC.claims, typ: "gjallar-consent/v2" }))).toBe("wrong_typ");
  });

  it("refuses a tool other than the proposal's", () => {
    expect(reasonOf(sign({ ...VEC.claims, tool: "cancel_hotel" }))).toBe("tool_mismatch");
  });

  it("refuses missing or mistyped claims", () => {
    for (const name of ["jti", "tool", "act", "rdm"]) {
      const claims: Record<string, unknown> = { ...VEC.claims };
      delete claims[name];
      expect(reasonOf(sign(claims))).toBe(`missing_${name}`);
      expect(reasonOf(sign({ ...VEC.claims, [name]: 7 }))).toBe(`missing_${name}`);
      expect(reasonOf(sign({ ...VEC.claims, [name]: "" }))).toBe(`missing_${name}`);
    }
    for (const value of [true, "1791000180", 1791000180.5, 2 ** 53, null]) {
      expect(reasonOf(sign({ ...VEC.claims, exp: value }))).toBe("bad_times");
      expect(reasonOf(sign({ ...VEC.claims, iat: value }))).toBe("bad_times");
    }
  });

  it("refuses claims that are not a JSON object", () => {
    expect(reasonOf(signRaw(Buffer.from("[1,2]")))).toBe("claims_unreadable");
    expect(reasonOf(signRaw(Buffer.from("{not json")))).toBe("claims_unreadable");
    expect(reasonOf(signRaw(Buffer.from([0xff, 0xfe])))).toBe("claims_unreadable");
  });
});

describe("proposal validation", () => {
  const base = () => clone(VEC.proposal);
  const refuse = (proposal: unknown, pattern: RegExp) => {
    let error: unknown;
    try {
      validateProposal(proposal);
    } catch (e) {
      error = e;
    }
    expect(error).toBeInstanceOf(ProposalError);
    expect((error as ProposalError).reason).toMatch(pattern);
  };

  it("accepts the vector and returns a frozen copy", () => {
    const input = base();
    const out = validateProposal(input);
    expect(out).toEqual(VEC.proposal);
    expect(out).not.toBe(input);
    expect(Object.isFrozen(out)).toBe(true);
    expect(Object.isFrozen(out.params)).toBe(true);
    expect(Object.isFrozen(out.params["tags"])).toBe(true);
  });

  it("accepts the optional members absent", () => {
    const p = base();
    delete p.amount;
    delete p.counterparty;
    expect(proposalCanonical(validateProposal(p))).not.toContain("amount");
  });

  it("refuses floats everywhere", () => {
    const p = base();
    p.params.nights = 2.5;
    refuse(p, /^params\.nights: floats are not allowed$/);
    const q = base();
    q.amount.minor = 900.5;
    refuse(q, /^amount\.minor: /);
    const r = base();
    r.params.tags = ["a", 1.5];
    refuse(r, /^params\.tags: floats are not allowed$/);
    for (const n of [Number.NaN, Number.POSITIVE_INFINITY]) {
      const s = base();
      s.params.nights = n;
      refuse(s, /^params\.nights: /);
    }
  });

  it("refuses integers beyond 2^53 - 1", () => {
    const ok = base();
    ok.params.nights = 2 ** 53 - 1;
    ok.params.promo = -(2 ** 53 - 1);
    expect(() => validateProposal(ok)).not.toThrow();
    const p = base();
    p.params.nights = 2 ** 53;
    refuse(p, /^params\.nights: integers must be between -9007199254740991 and 9007199254740991$/);
    const q = base();
    q.amount.minor = 2 ** 53;
    refuse(q, /^amount\.minor: /);
  });

  it("refuses nested objects and lists inside lists, and objects as values", () => {
    const p = base();
    p.params.tags = [{ a: 1 }];
    refuse(p, /^params\.tags: nested objects and lists are not allowed$/);
    const q = base();
    q.params.tags = [["a"]];
    refuse(q, /^params\.tags: /);
    const r = base();
    r.params.room = { type: "double" };
    refuse(r, /^params\.room: /);
  });

  it("refuses unsupported value types", () => {
    for (const [value, name] of [[BigInt(1), "bigint"], [new Date(0), "Date"], [() => 1, "function"], [Symbol("x"), "symbol"]]) {
      const p = base();
      p.params.odd = value;
      refuse(p, new RegExp(`^params\\.odd: ${String(name)} values are not allowed$`));
    }
  });

  it("refuses bad parameter keys", () => {
    for (const key of ["1abc", "has-dash", "a".repeat(33), "été", "_lead", "sp ace"]) {
      const p = base();
      p.params = { [key]: 1 };
      refuse(p, /^params: keys must match \^\[A-Za-z\]\[A-Za-z0-9_\]\{0,31\}\$$/);
    }
    const ok = base();
    ok.params = { ["a".repeat(32)]: 1 };
    expect(() => validateProposal(ok)).not.toThrow();
  });

  it("refuses more than 12 parameters", () => {
    const params = Object.fromEntries(Array.from({ length: 13 }, (_, i) => [`p${i}`, i]));
    const p = base();
    p.params = params;
    refuse(p, /^params: at most 12 keys$/);
    p.params = Object.fromEntries(Object.entries(params).slice(0, 12));
    expect(() => validateProposal(p)).not.toThrow();
  });

  it("refuses strings over 200 characters, counted by code point", () => {
    const ok = base();
    ok.params.note = "\u{1F600}".repeat(200);
    expect(() => validateProposal(ok)).not.toThrow();
    const p = base();
    p.params.note = "x".repeat(201);
    refuse(p, /^params\.note: strings are at most 200 characters$/);
    const q = base();
    q.params.tags = ["x".repeat(201)];
    refuse(q, /^params\.tags: /);
  });

  it("refuses a string with a control or invisible character, wherever a string goes", () => {
    const hidden = /^params\.note: a string with a control or invisible character$/;
    // Cf: right-to-left override, zero width space, a tag character; Cc: a
    // newline; Zl / Zp: the line and paragraph separators.
    for (const text of ["pay \u202Eevil", "a\u200Bb", "x\u{E0041}", "line\nbreak", "a\u2028b", "a\u2029b", "tab\t"]) {
      const p = base();
      p.params.note = text;
      refuse(p, hidden);
    }
    // Cs: 200 UTF-16 units of an emoji cut in half leave its high surrogate alone.
    const cut = ("x".repeat(199) + "\u{1F600}").slice(0, 200);
    const p = base();
    p.params.note = cut;
    refuse(p, hidden);
    const q = base();
    q.params.tags = ["ok", "\udc00 low"];
    refuse(q, /^params\.tags: a string with a control or invisible character$/);
    for (const text of ["Hotel \ud83d", "Hotel\u200B A", "Hotel\nA"]) {
      const r = base();
      r.counterparty = text;
      refuse(r, /^counterparty: a string with a control or invisible character$/);
    }
    const whole = base();
    whole.params.note = "x".repeat(198) + "\u{1F600}";
    expect(() => validateProposal(whole)).not.toThrow();
    // The vector itself (CJK, an emoji) stays valid.
    expect(() => validateProposal(VEC.proposal)).not.toThrow();
  });

  it("refuses lists over 10 items", () => {
    const p = base();
    p.params.tags = Array.from({ length: 11 }, (_, i) => `t${i}`);
    refuse(p, /^params\.tags: lists hold at most 10 items$/);
  });

  it("refuses a canonical form over 4096 bytes", () => {
    const p = base();
    p.params = { a: "陳".repeat(200), b: "陳".repeat(200), c: "陳".repeat(200), d: "陳".repeat(200) };
    refuse(p, /^the proposal is over 4096 bytes in canonical form$/);
  });

  it("checks every top-level member", () => {
    const amountShape = /^amount must be an object with exactly minor and currency$/;
    const minor = /^amount\.minor: an integer from 0 to 9007199254740991$/;
    const currency = /^amount\.currency: three capital letters \(ISO 4217\)$/;
    const counterparty = /^counterparty must be a string of 1 to 80 characters$/;
    const tool = /^tool must match \^\[A-Za-z\]\[A-Za-z0-9_\.-\]\{0,63\}\$$/;
    const cases: Array<[(p: Record<string, any>) => void, RegExp]> = [
      [(p) => { p.v = 2; }, /^v must be 1$/],
      [(p) => { p.v = true; }, /^v must be 1$/],
      [(p) => { p.v = "1"; }, /^v must be 1$/],
      [(p) => { p.action = "read"; }, /^action must be one of write, pay, send, delete$/],
      [(p) => { p.tool = "1bad"; }, tool],
      [(p) => { p.tool = "book_hotel\n"; }, tool],
      [(p) => { p.tool = "a".repeat(65); }, tool],
      [(p) => { p.params = [1]; }, /^params must be an object$/],
      [(p) => { p.amount = null; }, amountShape],
      [(p) => { p.amount = { minor: 1, currency: "HKD", extra: 1 }; }, amountShape],
      [(p) => { p.amount = { minor: 1 }; }, amountShape],
      [(p) => { p.amount.minor = -1; }, minor],
      [(p) => { p.amount.minor = true; }, minor],
      [(p) => { p.amount.minor = "90000"; }, minor],
      [(p) => { p.amount.currency = "hkd"; }, currency],
      [(p) => { p.amount.currency = "HKDD"; }, currency],
      [(p) => { p.counterparty = ""; }, counterparty],
      [(p) => { p.counterparty = "x".repeat(81); }, counterparty],
      [(p) => { p.counterparty = null; }, counterparty],
      [(p) => { delete p.reversible; }, /^missing reversible$/],
      [(p) => { delete p.v; }, /^missing v$/],
      [(p) => { p.reversible = "false"; }, /^reversible must be true or false$/],
      [(p) => { p.extra = 1; }, /^unknown keys are not allowed$/],
    ];
    for (const [mutate, pattern] of cases) {
      const p = base();
      mutate(p);
      refuse(p, pattern);
    }
    refuse(null, /^the proposal must be an object$/);
    refuse([], /^the proposal must be an object$/);
  });

  it("drops members whose value is undefined, as JSON would", () => {
    const p = base();
    p.params.promo = undefined;
    const out = validateProposal(p);
    expect("promo" in out.params).toBe(false);
  });
});

describe("a confirm need carrying a proposal", () => {
  const proposal = () => validateProposal(VEC.proposal);
  const confirmInit = () => ({
    kind: "confirm" as const,
    options: ["Approve", "Decline"],
    allowFreeText: false,
    proposal: proposal(),
  });

  it("puts the proposal last in its wire form", () => {
    const need = new Need(VEC.field, "Approve this payment?", confirmInit());
    const wire = need.asDict();
    expect(Object.keys(wire)).toEqual(["field", "question", "kind", "options", "required", "allow_free_text", "proposal"]);
    expect(wire["proposal"]).toEqual(VEC.proposal);
    expect(wire["proposal"]).not.toBe(need.proposal);
  });

  it("leaves the wire form unchanged without one", () => {
    const need = needInput("city", "Which city?").needs[0]!;
    expect(need.proposal).toBeUndefined();
    expect(Object.keys(need.asDict())).toEqual(["field", "question", "kind", "options", "required", "allow_free_text"]);
    expect(JSON.stringify(need.asDict())).toBe(
      '{"field":"city","question":"Which city?","kind":"value","options":[],"required":true,"allow_free_text":true}',
    );
  });

  it("is only allowed on a confirm", () => {
    expect(() => new Need(VEC.field, "?", { kind: "choice", options: ["Approve", "Decline"], proposal: proposal() })).toThrow(
      /proposal: confirm_required/,
    );
  });

  it("must use the field its proposal hashes to", () => {
    expect(() => new Need("consent_000000000000000000000000", "?", confirmInit())).toThrow(/proposal: field_mismatch/);
  });

  it("refuses an invalid proposal", () => {
    const bad = clone(VEC.proposal);
    bad.params.nights = 2.5;
    expect(() => new Need(VEC.field, "?", { ...confirmInit(), proposal: bad })).toThrow(/proposal: invalid_value/);
  });
});

describe("redeemReceipt", () => {
  const reply = (status: number, body: unknown) =>
    async () => new Response(typeof body === "string" ? body : JSON.stringify(body), { status });

  it("posts the receipt and returns the status Gjallar gave", async () => {
    const calls: Array<{ url: string; init: RequestInit }> = [];
    for (const status of ["redeemed", "already_redeemed", "revoked", "expired", "unknown"]) {
      const fetchImpl = async (url: string | URL | Request, init?: RequestInit) => {
        calls.push({ url: String(url), init: init ?? {} });
        return new Response(JSON.stringify({ status }), { status: 200 });
      };
      expect(await redeemReceipt("https://api.example.com/api/v1/consent/redeem", "r.s", { fetchImpl })).toBe(status);
    }
    expect(calls[0]!.url).toBe("https://api.example.com/api/v1/consent/redeem");
    expect(calls[0]!.init.method).toBe("POST");
    expect(JSON.parse(String(calls[0]!.init.body))).toEqual({ receipt: "r.s" });
    expect(calls[0]!.init.redirect).toBe("manual");
  });

  it("names the same seven statuses as Python", () => {
    expect([...REDEEM_STATUSES]).toEqual([
      "redeemed",
      "already_redeemed",
      "revoked",
      "expired",
      "unknown",
      "invalid",
      "unavailable",
    ]);
  });

  it("reads at most 4 KB of an answer", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const big = { status: "redeemed", pad: "x".repeat(5000) };
    expect(await redeemReceipt("https://api.example.com/r", "r.s", { fetchImpl: reply(200, big) })).toBe("unavailable");
    expect(warn.mock.calls.map((c) => String(c[0]))).toEqual(["[gjallar] consent redeem answered a body over 4096 bytes"]);
  });

  it("reads anything but an HTTP 200 with a status as unavailable", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const url = "https://api.example.com/r";
    expect(await redeemReceipt(url, "r.s", { fetchImpl: reply(400, { status: "invalid" }) })).toBe("unavailable");
    expect(await redeemReceipt(url, "r.s", { fetchImpl: reply(500, { status: "redeemed" }) })).toBe("unavailable");
    expect(await redeemReceipt(url, "r.s", { fetchImpl: reply(302, { status: "redeemed" }) })).toBe("unavailable");
    expect(await redeemReceipt(url, "r.s", { fetchImpl: reply(200, "not json") })).toBe("unavailable");
    expect(await redeemReceipt(url, "r.s", { fetchImpl: reply(200, ["redeemed"]) })).toBe("unavailable");
    expect(await redeemReceipt(url, "r.s", { fetchImpl: reply(200, { status: 1 }) })).toBe("unavailable");
    // Any other status string is Gjallar's to name; the guard runs only on "redeemed".
    expect(await redeemReceipt(url, "r.s", { fetchImpl: reply(200, { status: "maybe" }) })).toBe("maybe");
    expect(warn.mock.calls.map((c) => String(c[0]))).toEqual([
      "[gjallar] consent redeem answered HTTP 400",
      "[gjallar] consent redeem answered HTTP 500",
      "[gjallar] consent redeem answered HTTP 302",
      "[gjallar] consent redeem answered a body that is not readable JSON",
      "[gjallar] consent redeem answered no status",
      "[gjallar] consent redeem answered no status",
    ]);
    const boom = async () => {
      throw new TypeError("fetch failed");
    };
    expect(await redeemReceipt(url, "r.s", { fetchImpl: boom })).toBe("unavailable");
  });

  it("gives up after its timeout", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const hang = (_url: string | URL | Request, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(init.signal?.reason));
      });
    expect(await redeemReceipt("https://api.example.com/r", "r.s", { fetchImpl: hang, timeoutMs: 20 })).toBe(
      "unavailable",
    );
  });

  it("refuses plain http except on a loopback host", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const fetchImpl = vi.fn(reply(200, { status: "redeemed" }));
    for (const url of ["http://api.example.com/r", "ftp://api.example.com/r", "not a url", "http://10.0.0.1/r"]) {
      expect(await redeemReceipt(url, "r.s", { fetchImpl })).toBe("unavailable");
    }
    expect(fetchImpl).not.toHaveBeenCalled();
    for (const url of ["http://127.0.0.1:9/r", "http://localhost:9/r", "http://[::1]:9/r"]) {
      expect(await redeemReceipt(url, "r.s", { fetchImpl })).toBe("redeemed");
    }
  });

  it("is not fooled by hosts that only look like loopback", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const fetchImpl = vi.fn(reply(200, { status: "redeemed" }));
    for (const url of [
      "http://localhost.evil.com/r",
      "http://127.0.0.1.evil.com/r",
      "http://127.0.0.1@evil.com/r",
      "http://[::ffff:127.0.0.1]/r",
    ]) {
      expect(await redeemReceipt(url, "r.s", { fetchImpl })).toBe("unavailable");
    }
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("never follows a redirect", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    let followed = 0;
    const target = http.createServer((_req, res) => {
      followed += 1;
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ status: "redeemed" }));
    });
    target.listen(0, "127.0.0.1");
    await once(target, "listening");
    const targetPort = (target.address() as AddressInfo).port;
    const redirect = http.createServer((_req, res) => {
      res.writeHead(307, { location: `http://127.0.0.1:${targetPort}/redeem` });
      res.end();
    });
    redirect.listen(0, "127.0.0.1");
    await once(redirect, "listening");
    const redirectPort = (redirect.address() as AddressInfo).port;
    try {
      expect(await redeemReceipt(`http://127.0.0.1:${redirectPort}/redeem`, "c.s")).toBe("unavailable");
      expect(followed).toBe(0);
    } finally {
      await new Promise<void>((resolve) => redirect.close(() => resolve()));
      await new Promise<void>((resolve) => target.close(() => resolve()));
    }
  });

  it("reaches a real loopback server", async () => {
    const bodies: string[] = [];
    const server = http.createServer((req, res) => {
      let body = "";
      req.on("data", (c: Buffer) => (body += c.toString()));
      req.on("end", () => {
        bodies.push(body);
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({ status: "redeemed" }));
      });
    });
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    const { port } = server.address() as AddressInfo;
    try {
      expect(await redeemReceipt(`http://127.0.0.1:${port}/api/v1/consent/redeem`, "c.s")).toBe("redeemed");
      expect(bodies).toEqual(['{"receipt":"c.s"}']);
    } finally {
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});
