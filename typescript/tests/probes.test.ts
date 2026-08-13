/**
 * Probe-runner tests — mirrors the probe-runner + guard-rejection parts of
 * the Python suite `tests/test_capability_probes.py` (Tasks 5 & 6 there;
 * Tasks 1-3 are locked by capabilities.test.ts).
 */

import { mkdtempSync, existsSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";

import { CapabilitySpec, CapabilityState, Probe, Assertion } from "../src/capabilities.js";
import { ProbeReport, ProbeResult, runProbes, writeReport } from "../src/probes.js";
import { GjallarAgent } from "../src/agent.js";

/** JSON-RPC success envelope exactly as the /a2a server replies. */
function successEnvelope(reply: string): Record<string, unknown> {
  return {
    jsonrpc: "2.0",
    id: "probe",
    result: {
      artifacts: [{ parts: [{ kind: "text", text: reply }] }],
      taskId: "task-1",
    },
  };
}

function bookingSpecs(): Record<string, CapabilitySpec> {
  return {
    reservations: new CapabilitySpec({
      id: "reservations",
      behavior: "book",
      probe: new Probe({ exampleInput: "book for 2", expect: Probe.contains("confirm") }),
    }),
  };
}

// --- live probe runner (Task 5) ---------------------------------------------

describe("runProbes", () => {
  it("passes when the live reply satisfies the assertion, fails otherwise", async () => {
    const report = await runProbes(bookingSpecs(), {
      post: () => successEnvelope("Confirmed!"),
    });
    expect(report.results[0]!.state).toBe(CapabilityState.PASSING);
    expect(report.passed).toBe(true);

    const report2 = await runProbes(bookingSpecs(), {
      post: () => successEnvelope("Sorry, fully booked"),
    });
    expect(report2.results[0]!.state).toBe(CapabilityState.FAILING);
    expect(report2.passed).toBe(false);
    expect(report2.results[0]!.why).toBeTruthy(); // What/Why/Fix populated
    expect(report2.results[0]!.what).toContain("probe for 'reservations' expected:");
    expect(report2.results[0]!.why).toContain("the live reply was:");
    expect(report2.results[0]!.fix).toContain(
      "fix the handler so 'reservations' satisfies its probe, or correct the probe",
    );
  });

  it("sends the exact JSON-RPC probe body over the wire", async () => {
    const bodies: Array<Record<string, unknown>> = [];
    await runProbes(bookingSpecs(), {
      post: (body) => {
        bodies.push(body);
        return successEnvelope("confirmed");
      },
    });
    expect(bodies).toEqual([
      {
        jsonrpc: "2.0",
        id: "probe",
        method: "message/send",
        params: {
          message: {
            messageId: "probe-1",
            role: "user",
            parts: [{ kind: "text", text: "book for 2" }],
            kind: "message",
          },
        },
      },
    ]);
  });

  it("awaits an async post (HTTP probing path)", async () => {
    const report = await runProbes(bookingSpecs(), {
      post: async () => successEnvelope("Confirmed!"),
    });
    expect(report.passed).toBe(true);
  });

  it("marks a spec without a probe UNVERIFIABLE and never posts", async () => {
    const specs = { menu: new CapabilitySpec({ id: "menu", behavior: "answer" }) };
    let posted = 0;
    const report = await runProbes(specs, {
      post: () => {
        posted += 1;
        return {};
      },
    });
    expect(posted).toBe(0);
    const r = report.results[0]!;
    expect(r.state).toBe(CapabilityState.UNVERIFIABLE);
    expect(r.assertion).toBe("(none)");
    expect(r.detail).toBe("no probe declared");
    expect(r.what).toBe("capability 'menu' declares no probe");
    expect(r.why).toBe("it can never be proven and cannot reach 'passing'");
    expect(r.fix).toBe("add probe=Probe(example_input=..., expect=...) to capability 'menu'");
    expect(report.passed).toBe(false);
  });

  it("joins multi-part replies and reads the direct {response} shape", async () => {
    const multi = await runProbes(bookingSpecs(), {
      post: () => ({
        result: { artifacts: [{ parts: [{ text: "Con" }, { text: "firmed!" }] }] },
      }),
    });
    expect(multi.results[0]!.state).toBe(CapabilityState.PASSING);

    const direct = await runProbes(bookingSpecs(), {
      post: () => ({ response: "Confirmed!" }),
    });
    expect(direct.results[0]!.state).toBe(CapabilityState.PASSING);
  });

  it("flows requestId into the report; an empty report never passes", async () => {
    const report = await runProbes({}, { post: () => ({}), requestId: "req-9" });
    expect(report.requestId).toBe("req-9");
    expect(report.results).toEqual([]);
    expect(report.passed).toBe(false); // bool(results) and all(...) — Python
    expect(new ProbeReport().passed).toBe(false);
  });

  it("runs through agent.verifyCapabilities with an injected post", async () => {
    const agent = new GjallarAgent({ name: "Bella" });
    agent.capabilitySpecs = bookingSpecs();
    const report = await agent.verifyCapabilities({
      post: () => successEnvelope("Confirmed!"),
    });
    expect(report.results[0]!.state).toBe(CapabilityState.PASSING);
    expect(report.passed).toBe(true);
  });
});

// --- guard-rejection detection ----------------------------------------------

describe("guard-rejection detection", () => {
  /** The JSON-RPC error envelope /a2a emits for a strict-mode HarnessReject. */
  function strictRejectEnvelope(): Record<string, unknown> {
    return {
      jsonrpc: "2.0",
      id: "probe",
      error: {
        code: -32001,
        message: "request carried no invocationProof",
        data: {
          reason: "missing_proof",
          what: "request carried no invocationProof",
          why: "an unsigned call may be a spoofer harvesting your LLM budget",
          fix: "ensure the call originates from the Gjallar network, or set signature_mode='warn'/'open'",
          request_id: "r-1",
        },
      },
    };
  }

  it("reports the GUARD (not the handler) when a strict agent 401s the probe", async () => {
    // Probes are unsigned, so a strict-mode agent rejects them before the
    // handler runs. The report must say the GUARD rejected the probe — not
    // present the -32001 error envelope as the agent's reply and diff it
    // against the expectation ('expected to contain confirmed'), which
    // misdirects the operator into debugging a handler that never ran.
    const specs = {
      res: new CapabilitySpec({
        id: "res",
        probe: new Probe({ exampleInput: "book", expect: Assertion.contains("confirmed") }),
      }),
    };
    const report = await runProbes(specs, { post: () => strictRejectEnvelope() });

    expect(report.results).toHaveLength(1);
    const r = report.results[0]!;
    expect(r.state).toBe(CapabilityState.FAILING);
    expect(r.what).toContain("missing_proof");
    expect(r.what).toContain("handler never ran");
    expect(r.fix).toContain("strict");
    expect(r.fix).toContain("signature_mode='warn'");
    expect(r.detail).toBe("harness guard rejected the probe (missing_proof)");
    expect(r.why).toBe("an unsigned call may be a spoofer harvesting your LLM budget");
    expect(r.probeInput).toBe("book");
    expect(r.assertion).toBe("contains");

    // Sanity: the same probe WITHOUT the guard envelope passes.
    const open = await runProbes(specs, { post: () => successEnvelope("confirmed") });
    expect(open.results[0]!.state).toBe(CapabilityState.PASSING);
  });

  it("detects the direct-shape guard envelope and keeps the guard's own fix", async () => {
    const report = await runProbes(bookingSpecs(), {
      post: () => ({
        error: "rate limit exceeded: 60/min",
        reason: "rate_limited",
        why: "too many requests from this client",
        fix: "slow down and retry after the window",
        request_id: "r-2",
      }),
    });
    const r = report.results[0]!;
    expect(r.state).toBe(CapabilityState.FAILING);
    expect(r.what).toBe(
      "probe for 'reservations' was rejected by the agent's rate_limited guard — the handler never ran",
    );
    expect(r.why).toBe("too many requests from this client");
    expect(r.fix).toBe("slow down and retry after the window");
  });

  it("falls back to a generic fix/why when the guard envelope omits them", async () => {
    const report = await runProbes(bookingSpecs(), {
      post: () => ({
        jsonrpc: "2.0",
        id: "probe",
        error: {
          code: -32003,
          message: "input rejected",
          data: { reason: "input_rejected", why: "", fix: "" },
        },
      }),
    });
    const r = report.results[0]!;
    expect(r.state).toBe(CapabilityState.FAILING);
    expect(r.fix).toBe("resolve the input_rejected rejection, then re-run the probe");
    // why falls back to the guard's what, then to the generic pipeline line.
    expect(r.why).toBe("input rejected");

    const bare = await runProbes(bookingSpecs(), {
      post: () => ({ error: { code: -1, message: "", data: { reason: "boom" } } }),
    });
    expect(bare.results[0]!.why).toBe(
      "the guard pipeline rejected the request before the handler",
    );
  });

  it("does NOT treat a reason-less JSON-RPC error as a guard rejection", async () => {
    // e.g. -32601 method-not-found has no data.reason: falls through to the
    // normal assertion diff over the serialized envelope.
    const envelope = {
      jsonrpc: "2.0",
      id: "probe",
      error: { code: -32601, message: "Method not found" },
    };
    const report = await runProbes(bookingSpecs(), { post: () => envelope });
    const r = report.results[0]!;
    expect(r.state).toBe(CapabilityState.FAILING);
    expect(r.detail).toBe("expected to contain 'confirm'");
    expect(r.what).toContain("expected:");
    expect(r.why).toContain("the live reply was:");
  });
});

// --- durable report (Task 6) --------------------------------------------------

describe("writeReport", () => {
  const tmpDirs: string[] = [];
  afterEach(() => {
    for (const d of tmpDirs.splice(0)) rmSync(d, { recursive: true, force: true });
  });

  it("emits the exact wire JSON to .gjallar/probe_report.json", () => {
    const root = mkdtempSync(join(tmpdir(), "gjallar-probes-"));
    tmpDirs.push(root);
    const report = new ProbeReport({
      results: [
        new ProbeResult({
          id: "menu",
          state: CapabilityState.PASSING,
          probeInput: "hi",
          assertion: "contains",
          detail: "matched",
        }),
      ],
      requestId: "req-123",
    });
    const path = writeReport(report, { root, generatedAt: "2026-06-22T00:00:00Z" });
    expect(path).toBe(join(root, ".gjallar", "probe_report.json"));
    const data = JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;
    expect(data["request_id"]).toBe("req-123");
    expect(data["generated_at"]).toBe("2026-06-22T00:00:00Z");
    expect(data["passed"]).toBe(true);
    expect((data["results"] as unknown[])[0]).toEqual({
      id: "menu",
      state: "passing",
      probe_input: "hi",
      assertion: "contains",
      detail: "matched",
      what: "",
      why: "",
      fix: "",
    });
    // Atomic write: no tmp file left behind.
    expect(existsSync(`${path}.tmp`)).toBe(false);
  });
});
