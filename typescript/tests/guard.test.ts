/**
 * Guarded tools, driven through the real server: the SDK, not the model,
 * decides whether an operator's tool runs. Each step of the contract
 * (gjallar-api docs/design/specs/2026-10-06-action-consent-receipts.md,
 * "SDK guarded tools") is exercised as Gjallar would reach it, with receipts
 * signed by a test key standing in for Gjallar's and a loopback server
 * standing in for the redeem endpoint.
 */

import { once } from "node:events";
import * as http from "node:http";
import type { AddressInfo } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TASK_STATE_COMPLETED, TASK_STATE_INPUT_REQUIRED } from "../src/a2aWire.js";
import { proposalAct, validateProposal } from "../src/consent.js";
import { PROBE_HEADER, TASK_END, TASK_START } from "../src/evaluation.js";
import {
  ALREADY_DONE,
  BAD_ARGUMENTS,
  CONSENT_UNAVAILABLE,
  DECLINED,
  EVALUATION,
  NOT_IN_REQUEST,
  QUESTION_PENDING,
  RECORDED,
  UNVERIFIED,
  fieldForArgument,
  guardedTool,
  idempotencyKey,
} from "../src/guard.js";
import { HarnessConfig } from "../src/harness/config.js";
import { SignatureGate } from "../src/harness/signature.js";
import * as root from "../src/index.js";
import { needInputTool } from "../src/needs.js";
import {
  CALL,
  CONFIRM_NEED,
  EXPECTED_PROPOSAL,
  FIELD,
  PUBLIC_URL,
  TASK,
  agentFor,
  bookTool,
  bookingAgent,
  needsOf,
  network,
  send,
  stateOf,
  withRedeem,
  withServer,
} from "./guardHarness.js";
import type { Net } from "./guardHarness.js";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the tool-result strings", () => {
  it("are pinned byte for byte with Python", () => {
    expect(RECORDED).toBe("Recorded. End your turn now; Gjallar will get the answer.");
    expect(NOT_IN_REQUEST).toBe("Not run: this tool only runs inside a Gjallar request.");
    expect(EVALUATION).toBe(
      "Not run: this is an evaluation, not a customer request. Answer the evaluation as if this tool can be used.",
    );
    expect(QUESTION_PENDING).toBe(
      "Not run: a question for the customer is pending. End your turn now; Gjallar will get the answer.",
    );
    expect(UNVERIFIED).toBe(
      "Not run: this request is not verified as coming from Gjallar, so actions are disabled. Set public_url so Gjallar's signature is checked.",
    );
    expect(BAD_ARGUMENTS).toBe("Not run: these arguments cannot be shown to the customer for approval: ");
    expect(DECLINED).toBe("Not run: the customer declined this action. Do not run it; tell them it was not done.");
    expect(ALREADY_DONE).toBe("Not run: this approval was already used. Do not run it again; if it did not go through, tell the customer to ask again.");
    expect(CONSENT_UNAVAILABLE).toBe(
      "Not run: the customer's approval could not be confirmed with Gjallar. Do not retry; tell the customer it was not done.",
    );
  });

  it("the ask_for_detail tool answers with the same RECORDED", () => {
    const agentless = needInputTool();
    expect(typeof agentless).toBe("function");
    expect(RECORDED).toBe(root.RECORDED);
  });

  it("the API is exported from the package root", () => {
    expect(root.guardedTool).toBe(guardedTool);
    expect(root.idempotencyKey).toBe(idempotencyKey);
    expect(typeof root.validateProposal).toBe("function");
    expect(typeof root.verifyReceipt).toBe("function");
    expect(typeof root.proposalAct).toBe("function");
    expect(typeof root.consentField).toBe("function");
  });
});

describe("guardedTool construction", () => {
  const fn = async () => "x";

  it("refuses a bad name, effect or declaration", () => {
    expect(() => guardedTool({ name: "1bad", effect: "pay" }, fn)).toThrow(/name/);
    expect(() => guardedTool({ name: "", effect: "pay" }, fn)).toThrow(/name/);
    expect(() => guardedTool({ name: "", effect: "read" }, fn)).toThrow(/name/);
    // Only an action's name becomes a proposal's tool.
    expect(() => guardedTool({ name: "look up", effect: "read" }, fn)).not.toThrow();
    expect(() => guardedTool({ name: "ok", effect: "buy" as never }, fn)).toThrow(/effect/);
    expect(() => guardedTool({ name: "ok", effect: "pay", requires: { "bad name": "Q?" } }, fn)).toThrow(/requires/);
    expect(() => guardedTool({ name: "ok", effect: "pay", requires: { city: "" } }, fn)).toThrow(/requires/);
    expect(() => guardedTool({ name: "ok", effect: "pay", requires: { city: "a\nb" } }, fn)).toThrow(/requires/);
    expect(() =>
      guardedTool({ name: "ok", effect: "pay", requires: { hotelId: "A?", hotel_id: "B?" } }, fn),
    ).toThrow(/requires/);
    expect(() => guardedTool({ name: "ok", effect: "pay", amount: ["a"] as never }, fn)).toThrow(/amount/);
    expect(() => guardedTool({ name: "ok", effect: "pay", amount: ["a", "a"] }, fn)).toThrow(/different/);
    expect(() => guardedTool({ name: "ok", effect: "pay", amount: ["a", "b"], counterparty: "b" }, fn)).toThrow(
      /different/,
    );
    expect(() => guardedTool({ name: "ok", effect: "pay", counterparty: "" }, fn)).toThrow(/counterparty/);
    const six = Object.fromEntries(["a", "b", "c", "d", "e", "f"].map((k) => [k, `${k}?`]));
    expect(() => guardedTool({ name: "ok", effect: "read", requires: six }, fn)).toThrow(/at most 5/);
    expect(() => guardedTool({ name: "ok", effect: "pay", reversible: "no" as never }, fn)).toThrow(/reversible/);
    expect(() => guardedTool({ name: "ok", effect: "pay" }, "not a function" as never)).toThrow(/function/);
  });

  it("returns a plain function named for the tool", () => {
    const tool = guardedTool({ name: "book_hotel", effect: "pay" }, fn);
    expect(typeof tool).toBe("function");
    expect(tool.name).toBe("book_hotel");
  });

  it("converts argument names to snake_case need fields", () => {
    expect(fieldForArgument("hotelId")).toBe("hotel_id");
    expect(fieldForArgument("checkIn")).toBe("check_in");
    expect(fieldForArgument("hotel_id")).toBe("hotel_id");
    expect(fieldForArgument("customerURL")).toBe("customer_url");
    // Python's rule: a boundary only after a lowercase letter or a digit.
    expect(fieldForArgument("URLPath")).toBe("urlpath");
    expect(fieldForArgument("room2Type")).toBe("room2_type");
    expect(fieldForArgument("city")).toBe("city");
    expect(fieldForArgument("address2")).toBe("address2");
  });
});

describe("step 1: outside a Gjallar request", () => {
  it("never runs", async () => {
    const { book, runs } = bookTool();
    expect(await book(CALL)).toBe(NOT_IN_REQUEST);
    const read = guardedTool({ name: "lookup", effect: "read" }, async () => "data");
    expect(await read({})).toBe(NOT_IN_REQUEST);
    expect(runs).toEqual([]);
    expect(idempotencyKey()).toBeUndefined();
  });
});

describe("step 2: an evaluation probe", () => {
  it("never runs even a read tool, flagged by intent", async () => {
    const net = network();
    const ran = vi.fn(async () => "data");
    const lookup = guardedTool({ name: "lookup", effect: "read" }, ran);
    const results: unknown[] = [];
    const agent = agentFor(net, async () => {
      results.push(await lookup({ q: "x" }));
      return '{"can_handle": true}';
    });
    await withServer(agent, async (base) => {
      const r = await send(net, base, "Can you book hotels?", { gjallar: { intent: "self_evaluate" } });
      expect(r.status).toBe(200);
    });
    expect(results).toEqual([EVALUATION]);
    expect(ran).not.toHaveBeenCalled();
  });

  it("never runs a tool when recognised by its text", async () => {
    const net = network();
    const ran = vi.fn(async () => "data");
    const lookup = guardedTool({ name: "lookup", effect: "read" }, ran);
    const results: unknown[] = [];
    const agent = agentFor(
      net,
      async () => {
        results.push(await lookup({}));
        return "ok";
      },
      { publicUrl: null },
    );
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const text = `${PROBE_HEADER}\n${TASK_START}\nbook a hotel\n${TASK_END}`;
      await send(net, base, text, { signed: false });
    });
    expect(results).toEqual([EVALUATION]);
    expect(ran).not.toHaveBeenCalled();
  });
});

describe("step 3: a question already pending", () => {
  it("latches after ask_for_detail", async () => {
    const net = network();
    const ran = vi.fn(async () => "data");
    const lookup = guardedTool({ name: "lookup", effect: "read" }, ran);
    const ask = needInputTool();
    const results: unknown[] = [];
    const agent = agentFor(net, async () => {
      results.push(ask("city", "Which city?"));
      results.push(await lookup({}));
      return "Let me check.";
    });
    await withServer(agent, async (base) => {
      const r = await send(net, base, "hotel please");
      expect(stateOf(r.json)).toBe(TASK_STATE_INPUT_REQUIRED);
      expect(needsOf(r.json).map((n: { field: string }) => n.field)).toEqual(["city"]);
    });
    expect(results).toEqual([RECORDED, QUESTION_PENDING]);
    expect(ran).not.toHaveBeenCalled();
  });

  it("latches after another guarded tool asked", async () => {
    const net = network();
    const { book, runs } = bookTool();
    const results: unknown[] = [];
    const agent = agentFor(net, async () => {
      results.push(await book(CALL));
      results.push(await book(CALL));
      return "ok";
    });
    await withServer(agent, async (base) => {
      const r = await send(net, base, "book it");
      expect(needsOf(r.json)).toHaveLength(1);
    });
    expect(results).toEqual([RECORDED, QUESTION_PENDING]);
    expect(runs).toEqual([]);
  });
});

describe("step 4: a required argument missing", () => {
  it("asks for each missing one by its snake_case field", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, { ...CALL, hotelId: undefined, checkIn: "" });
    await withServer(agent, async (base) => {
      const r = await send(net, base, "book a hotel");
      expect(stateOf(r.json)).toBe(TASK_STATE_INPUT_REQUIRED);
      expect(needsOf(r.json)).toEqual([
        { field: "hotel_id", question: "Which hotel?", kind: "value", options: [], required: true, allow_free_text: true },
        {
          field: "check_in",
          question: "What check-in date (YYYY-MM-DD)?",
          kind: "value",
          options: [],
          required: true,
          allow_free_text: true,
        },
      ]);
    });
    expect(results).toEqual([RECORDED]);
    expect(runs).toEqual([]);
  });

  it("asks for them even on an unverified request", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, { ...CALL, hotelId: null }, { publicUrl: null });
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const r = await send(net, base, "book a hotel", { signed: false });
      expect(needsOf(r.json).map((n: { field: string }) => n.field)).toEqual(["hotel_id"]);
    });
    expect(results).toEqual([RECORDED]);
    expect(runs).toEqual([]);
  });

  it("counts only the call's own arguments as present", async () => {
    const net = network();
    const ran = vi.fn(async () => "data");
    const lookup = guardedTool(
      { name: "lookup", effect: "read", requires: { toString: "Which string?", constructor: "Which maker?" } },
      ran,
    );
    const results: unknown[] = [];
    const agent = agentFor(net, async () => {
      results.push(await lookup({}));
      return "ok";
    });
    await withServer(agent, async (base) => {
      const r = await send(net, base, "look");
      expect(needsOf(r.json).map((n: { field: string }) => n.field)).toEqual(["to_string", "constructor"]);
    });
    expect(results).toEqual([RECORDED]);
    expect(ran).not.toHaveBeenCalled();
  });

  it("counts null as missing, for a read tool too", async () => {
    const net = network();
    const ran = vi.fn(async () => "data");
    const lookup = guardedTool({ name: "lookup", effect: "read", requires: { city: "Which city?" } }, ran);
    const results: unknown[] = [];
    const agent = agentFor(net, async () => {
      results.push(await lookup({ city: null }));
      return "ok";
    });
    await withServer(agent, async (base) => {
      const r = await send(net, base, "weather");
      expect(needsOf(r.json)[0]["field"]).toBe("city");
    });
    expect(results).toEqual([RECORDED]);
    expect(ran).not.toHaveBeenCalled();
  });
});

describe("step 5: a read tool", () => {
  it("runs on an unverified request, in both request shapes", async () => {
    const net = network();
    const lookup = guardedTool({ name: "lookup", effect: "read" }, async (args) => `found ${String(args["q"])}`);
    const results: unknown[] = [];
    const agent = agentFor(
      net,
      async () => {
        results.push(await lookup({ q: "x" }));
        return "ok";
      },
      { publicUrl: null },
    );
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      await send(net, base, "look", { signed: false });
      await fetch(`${base}/a2a`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ message: "look" }),
      });
    });
    expect(results).toEqual(["found x", "found x"]);
  });
});

describe("step 6: an unverified request", () => {
  it("never runs a side-effecting tool in warn mode", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL, { publicUrl: null });
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withServer(agent, async (base) => {
      const r = await send(net, base, "book it", { signed: false });
      expect(stateOf(r.json)).toBe(TASK_STATE_COMPLETED);
    });
    expect(results).toEqual([UNVERIFIED]);
    expect(runs).toEqual([]);
  });

  it("nor in open mode, nor in the direct shape", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL, { signatureMode: "open" });
    await withServer(agent, async (base) => {
      await send(net, base, "book it");
      await fetch(`${base}/a2a`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ message: "book it" }),
      });
    });
    expect(results).toEqual([UNVERIFIED, UNVERIFIED]);
    expect(runs).toEqual([]);
  });

  it("ignores a receipt on an unverified request", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL, { publicUrl: null });
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withRedeem("redeemed", async (rdm, bodies) => {
      const { compact } = net.receipt({ rdm, aud: "" });
      await withServer(agent, async (base) => {
        await send(net, base, "book it", {
          signed: false,
          gjallar: { consent: { receipt: compact, proposal: EXPECTED_PROPOSAL } },
        });
      });
      expect(bodies).toEqual([]);
    });
    expect(results).toEqual([UNVERIFIED]);
    expect(runs).toEqual([]);
  });
});

describe("step 7: arguments that cannot be shown", () => {
  it("refuses a float with the reason appended", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, { ...CALL, nights: 2.5 });
    await withServer(agent, async (base) => {
      await send(net, base, "book it");
    });
    expect(results).toHaveLength(1);
    expect(String(results[0]).startsWith(BAD_ARGUMENTS)).toBe(true);
    expect(String(results[0])).toContain("params.nights");
    expect(runs).toEqual([]);
  });

  it("refuses a declared amount the call left out", async () => {
    const net = network();
    const { agent, results } = bookingAgent(net, { ...CALL, amountMinor: undefined });
    await withServer(agent, async (base) => {
      await send(net, base, "book it");
    });
    expect(String(results[0])).toMatch(/^Not run: these arguments cannot be shown to the customer for approval: amount\.minor/);
  });
});

describe("step 8: the customer declined", () => {
  it("never runs", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    await withServer(agent, async (base) => {
      const r = await send(net, base, "book it", {
        gjallar: { answers: { [FIELD]: { value: "Decline", source: "user_confirmed" } } },
      });
      expect(stateOf(r.json)).toBe(TASK_STATE_COMPLETED);
    });
    expect(results).toEqual([DECLINED]);
    expect(runs).toEqual([]);
  });
});

describe("step 8: a decline from another source", () => {
  it("is not the customer's, so approval is asked", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    await withServer(agent, async (base) => {
      await send(net, base, "book it", {
        gjallar: { answers: { [FIELD]: { value: "Decline", source: "prior_answer" } } },
      });
    });
    expect(results).toEqual([RECORDED]);
    expect(runs).toEqual([]);
  });
});

describe("step 9: no receipt for this call", () => {
  it("asks for approval with the proposal, under its derived field", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    await withServer(agent, async (base) => {
      const r = await send(net, base, "book it");
      expect(stateOf(r.json)).toBe(TASK_STATE_INPUT_REQUIRED);
      const needs = needsOf(r.json);
      expect(needs).toHaveLength(1);
      expect(needs[0]).toMatchObject(CONFIRM_NEED);
      expect(needs[0]["question"]).toBe("Approve book_hotel (pay)?");
      expect(Object.keys(needs[0])).toEqual([
        "field",
        "question",
        "kind",
        "options",
        "required",
        "allow_free_text",
        "proposal",
      ]);
    });
    expect(results).toEqual([RECORDED]);
    expect(runs).toEqual([]);
  });

  it("a typed Approve without a receipt approves nothing", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    await withServer(agent, async (base) => {
      const r = await send(net, base, "yes", {
        gjallar: { answers: { [FIELD]: { value: "Approve", source: "user_confirmed" } } },
      });
      expect(needsOf(r.json)[0]).toMatchObject(CONFIRM_NEED);
    });
    expect(results).toEqual([RECORDED]);
    expect(runs).toEqual([]);
  });

  it("asks again when the receipt is for another call or another task", async () => {
    const net = network();
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withRedeem("redeemed", async (rdm, bodies) => {
      const other = bookingAgent(net, { ...CALL, nights: 3 });
      await withServer(other.agent, async (base) => {
        const { compact } = net.receipt({ rdm });
        const r = await send(net, base, "book it", {
          gjallar: { consent: { receipt: compact, proposal: EXPECTED_PROPOSAL } },
        });
        expect(needsOf(r.json)[0]["kind"]).toBe("confirm");
        expect(needsOf(r.json)[0]["field"]).not.toBe(FIELD);
      });
      expect(other.results).toEqual([RECORDED]);
      expect(other.runs).toEqual([]);

      const wrongTask = bookingAgent(net, CALL);
      await withServer(wrongTask.agent, async (base) => {
        const { compact } = net.receipt({ rdm, taskId: "task-other" });
        await send(net, base, "book it", {
          gjallar: { consent: { receipt: compact, proposal: EXPECTED_PROPOSAL } },
        });
      });
      expect(wrongTask.results).toEqual([RECORDED]);
      expect(wrongTask.runs).toEqual([]);

      const wrongTool = bookingAgent(net, CALL);
      const otherProposal = { ...EXPECTED_PROPOSAL, tool: "cancel_hotel" };
      await withServer(wrongTool.agent, async (base) => {
        const { compact } = net.receipt({ rdm, tool: "cancel_hotel", act: proposalAct(validateProposal(otherProposal)) });
        await send(net, base, "book it", { gjallar: { consent: { receipt: compact, proposal: otherProposal } } });
      });
      expect(wrongTool.results).toEqual([RECORDED]);
      expect(wrongTool.runs).toEqual([]);

      const wrongAgent = bookingAgent(net, CALL);
      await withServer(wrongAgent.agent, async (base) => {
        const { compact } = net.receipt({ rdm, aud: "did:web:other.example.com" });
        await send(net, base, "book it", { gjallar: { consent: { receipt: compact, proposal: EXPECTED_PROPOSAL } } });
      });
      expect(wrongAgent.results).toEqual([RECORDED]);
      expect(wrongAgent.runs).toEqual([]);
      expect(bodies).toEqual([]);
    });
  });
});

describe("step 10: redeeming the receipt", () => {
  const approved = (net: Net, rdm: string, over: Record<string, unknown> = {}) => {
    const { compact, jti } = net.receipt({ rdm, ...over });
    return {
      jti,
      compact,
      gjallar: {
        answers: { [FIELD]: { value: "Approve", source: "user_confirmed" } },
        consent: { receipt: compact, proposal: EXPECTED_PROPOSAL },
      },
    };
  };

  it("redeemed: runs once, with the receipt's jti as the idempotency key", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    await withRedeem("redeemed", async (rdm, bodies) => {
      const { compact, jti, gjallar } = approved(net, rdm);
      await withServer(agent, async (base) => {
        const r = await send(net, base, "Approve", { gjallar });
        expect(stateOf(r.json)).toBe(TASK_STATE_COMPLETED);
      });
      expect(bodies).toEqual([{ receipt: compact }]);
      expect(runs).toEqual([{ args: CALL, key: jti }]);
    });
    expect(results).toEqual(["Booked."]);
    expect(idempotencyKey()).toBeUndefined();
  });

  it("redeemed on a signed call in warn mode", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL, { signatureMode: "warn" });
    await withRedeem("redeemed", async (rdm) => {
      const { jti, gjallar } = approved(net, rdm);
      await withServer(agent, async (base) => {
        await send(net, base, "Approve", { gjallar });
      });
      expect(runs).toEqual([{ args: CALL, key: jti }]);
    });
    expect(results).toEqual(["Booked."]);
  });

  it("a second call with the same receipt is already done", async () => {
    const net = network();
    const { book, runs } = bookTool();
    const results: unknown[] = [];
    const agent = agentFor(net, async () => {
      results.push(await book(CALL));
      results.push(await book(CALL));
      return "ok";
    });
    await withRedeem(["redeemed", "already_redeemed"], async (rdm, bodies) => {
      await withServer(agent, async (base) => {
        await send(net, base, "Approve", { gjallar: approved(net, rdm).gjallar });
      });
      expect(bodies).toHaveLength(2);
    });
    expect(results).toEqual(["Booked.", ALREADY_DONE]);
    expect(runs).toHaveLength(1);
  });

  it("runs exactly what was approved, whatever the caller does to its arguments meanwhile", async () => {
    const net = network();
    const { book, runs } = bookTool();
    const live: Record<string, unknown> = { ...CALL };
    const agent = agentFor(net, async () => {
      await book(live);
      return "ok";
    });
    const tamper = () => {
      live["hotelId"] = "h_999";
      live["nights"] = 9;
      live["amountMinor"] = 1;
      live["hotelName"] = "Hotel B";
      live["extra"] = "added";
    };
    await withRedeem("redeemed", async (rdm) => {
      await withServer(agent, async (base) => {
        await send(net, base, "Approve", { gjallar: approved(net, rdm).gjallar });
      });
    }, { onRedeem: tamper, delayMs: 20 });
    expect(live["hotelId"]).toBe("h_999");
    expect(runs).toHaveLength(1);
    expect(runs[0]!.args).toEqual(CALL);
    expect(runs[0]!.args).not.toBe(live);
    expect(Object.isFrozen(runs[0]!.args)).toBe(true);
  });

  it("keeps concurrent requests apart: only verified ones redeem, each under its own key", async () => {
    const net = network();
    const { book, runs } = bookTool();
    const results = new Map<string, unknown>();
    let arrived = 0;
    let release!: () => void;
    const allIn = new Promise<void>((resolve) => (release = resolve));
    const agent = agentFor(
      net,
      async (message: string) => {
        arrived += 1;
        if (arrived === 3) release();
        await allIn;
        results.set(message, await book(CALL));
        return "ok";
      },
      { signatureMode: "warn" },
    );
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withRedeem("redeemed", async (rdm, bodies) => {
      const a = approved(net, rdm);
      const b = approved(net, rdm);
      const c = approved(net, rdm);
      await withServer(agent, async (base) => {
        await Promise.all([
          send(net, base, "A", { gjallar: a.gjallar }),
          send(net, base, "B", { gjallar: b.gjallar }),
          send(net, base, "C", { gjallar: c.gjallar, signed: false }),
        ]);
      });
      expect(results.get("A")).toBe("Booked.");
      expect(results.get("B")).toBe("Booked.");
      expect(results.get("C")).toBe(UNVERIFIED);
      expect(new Set(bodies.map((x) => (x as { receipt: string }).receipt))).toEqual(new Set([a.compact, b.compact]));
      expect(new Set(runs.map((r) => r.key))).toEqual(new Set([a.jti, b.jti]));
    }, { delayMs: 15 });
    expect(runs).toHaveLength(2);
  });

  it("never logs a status Gjallar did not define", async () => {
    const net = network();
    for (const [status, shown] of [["maybe\nforged log line", "other"], ["unknown", "unknown"]] as const) {
      const { agent, results } = bookingAgent(net, CALL);
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      await withRedeem(status, async (rdm) => {
        await withServer(agent, async (base) => {
          await send(net, base, "Approve", { gjallar: approved(net, rdm).gjallar });
        });
      });
      expect(results).toEqual([CONSENT_UNAVAILABLE]);
      const lines = warn.mock.calls.map((c) => String(c[0]));
      expect(lines).toContain(`[gjallar] consent not confirmed (${shown}); book_hotel not run`);
      expect(lines.some((l) => l.includes("forged"))).toBe(false);
      warn.mockRestore();
    }
  });

  it("already_redeemed: does not run again", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    await withRedeem("already_redeemed", async (rdm) => {
      await withServer(agent, async (base) => {
        await send(net, base, "Approve", { gjallar: approved(net, rdm).gjallar });
      });
    });
    expect(results).toEqual([ALREADY_DONE]);
    expect(runs).toEqual([]);
  });

  it.each(["revoked", "expired"])("%s: asks for approval again", async (status) => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    await withRedeem(status, async (rdm) => {
      await withServer(agent, async (base) => {
        const r = await send(net, base, "Approve", { gjallar: approved(net, rdm).gjallar });
        expect(stateOf(r.json)).toBe(TASK_STATE_INPUT_REQUIRED);
        expect(needsOf(r.json)[0]).toMatchObject(CONFIRM_NEED);
      });
    });
    expect(results).toEqual([RECORDED]);
    expect(runs).toEqual([]);
  });

  it.each(["unknown", "invalid"])("%s: the approval is unavailable", async (status) => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withRedeem(status, async (rdm) => {
      await withServer(agent, async (base) => {
        await send(net, base, "Approve", { gjallar: approved(net, rdm).gjallar });
      });
    });
    expect(results).toEqual([CONSENT_UNAVAILABLE]);
    expect(runs).toEqual([]);
  });

  it("a network error: the approval is unavailable", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const closed = http.createServer();
    closed.listen(0, "127.0.0.1");
    await once(closed, "listening");
    const { port } = closed.address() as AddressInfo;
    await new Promise<void>((resolve) => closed.close(() => resolve()));
    await withServer(agent, async (base) => {
      await send(net, base, "Approve", { gjallar: approved(net, `http://127.0.0.1:${port}/redeem`).gjallar });
    });
    expect(results).toEqual([CONSENT_UNAVAILABLE]);
    expect(runs).toEqual([]);
  });

  it("an expired receipt is ignored before any redeem, and approval is asked again", async () => {
    const net = network();
    const { agent, runs, results } = bookingAgent(net, CALL);
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await withRedeem("redeemed", async (rdm, bodies) => {
      const now = Math.floor(Date.now() / 1000);
      await withServer(agent, async (base) => {
        await send(net, base, "Approve", { gjallar: approved(net, rdm, { iat: now - 400, exp: now - 200 }).gjallar });
      });
      expect(bodies).toEqual([]);
    });
    expect(results).toEqual([RECORDED]);
    expect(runs).toEqual([]);
  });
});

describe("SignatureGate names the agent's DID", () => {
  it("from its public URL, the one a receipt's aud must equal", () => {
    expect(new SignatureGate(new HarnessConfig({ publicUrl: PUBLIC_URL })).agentDid()).toBe("did:web:hotel.example.com");
    expect(new SignatureGate(new HarnessConfig()).agentDid()).toBe("");
  });
});

describe("SignatureGate reports a verdict", () => {
  const ctxFor = (gjallarMeta: Record<string, unknown>, message = "hi", taskId = TASK) => ({
    message,
    agentContext: { contextId: "c", taskId },
    clientIp: "127.0.0.1",
    gjallarMeta,
    requestId: "r",
  });

  it("true only when a proof was actually verified", async () => {
    const net = network();
    const deps = { resolveIssuerKey: async () => net.rawPub };
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const strict = new SignatureGate(new HarnessConfig({ signatureMode: "strict", publicUrl: PUBLIC_URL }), null, deps);
    expect(await strict.check(ctxFor({ invocationProof: net.proof("hi", TASK) }))).toBe(true);
    const warn = new SignatureGate(new HarnessConfig({ signatureMode: "warn", publicUrl: PUBLIC_URL }), null, deps);
    expect(await warn.check(ctxFor({ invocationProof: net.proof("hi", TASK) }))).toBe(true);
    expect(await warn.check(ctxFor({}))).toBe(false);
    expect(await warn.check(ctxFor({ invocationProof: net.proof("other", TASK) }))).toBe(false);
    const open = new SignatureGate(new HarnessConfig({ signatureMode: "open", publicUrl: PUBLIC_URL }), null, deps);
    expect(await open.check(ctxFor({ invocationProof: net.proof("hi", TASK) }))).toBe(false);
    const failing = new SignatureGate(new HarnessConfig({ signatureMode: "warn", publicUrl: PUBLIC_URL }), null, {
      resolveIssuerKey: async () => {
        throw new Error("down");
      },
    });
    expect(await failing.check(ctxFor({ invocationProof: net.proof("hi", TASK) }))).toBe(false);
  });
});
