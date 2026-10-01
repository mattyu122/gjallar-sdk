/**
 * `gjallar verify` — the signature-gate rung and the self-evaluation rung.
 * Mirrors the Python suite `tests/test_verify.py`.
 *
 * The signature gate is one deliberately UNSIGNED message/send, where a
 * rejection is the good outcome — but only a rejection the AGENT explains: its
 * refusal names `missing_proof` in `error.data.reason`. A bare 401/403 is
 * something in front of the agent refusing everyone, a 200 is a WARN pointing
 * at GJALLAR_PUBLIC_URL, anything else is a FAIL. The self-evaluation rung sends
 * registration's own reachability call — the text `probe` flagged
 * intent=self_evaluate — and grades it as registration does; those cases run a
 * REAL SDK agent, because the claim under test is where the SDK routes the
 * flagged message (to `evalLlm`, which the smoke probe never reaches). The
 * other rungs, and the report around them, are locked in cli.test.ts.
 */

import { once } from "node:events";
import type { AddressInfo } from "node:net";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { A2A_CARD_PATH, buildA2ACard } from "../src/a2aCard.js";
import { buildLegacyMessageSendBody, buildSendMessageBody } from "../src/a2aWire.js";
import type { AgentCard, GjallarAgent } from "../src/agent.js";
import {
  EVAL_TIMEOUT_MS,
  REPLY_UNTESTED_HINT,
  SEND_TIMEOUT_MS,
  UNSIGNED_ACCEPTED_HINT,
  UNSIGNED_TIMED_OUT_HINT,
  cmdVerify,
  legacySelfEvaluationPayload,
  legacyUnsignedSendPayload,
  probeGate,
  probeUnsignedSend,
  selfEvaluationPayload,
  selfEvaluationVerdict,
  signatureGateVerdict,
  unsignedSendPayload,
} from "../src/commands/verify.js";
import type { GateProbe } from "../src/commands/verify.js";
import { createGjallarApp } from "../src/server.js";
import { buildAgent } from "../src/simple.js";

let stdoutLines: string[];

beforeEach(() => {
  stdoutLines = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    stdoutLines.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const stdout = (): string => stdoutLines.join("");

/** What one unsigned call learned: the status, and the reason the refusal gave. */
const gate = (status: number | null, reason: string | null = null): GateProbe => ({
  status,
  reason,
});

describe("signatureGateVerdict", () => {
  it.each([401, 403])("PASS on %s only when the agent's own refusal names the missing signature", (status) => {
    expect(signatureGateVerdict(gate(status, "missing_proof"), true)).toEqual([
      "PASS",
      "only the Gjallar network — it turned us away",
    ]);
  });

  // A proxy that refuses everyone looks identical on the status line.
  // Cloudflare Access, an ALB listener rule or basic auth left on the route all
  // answer 401 without a Gjallar error envelope. Grading that as a working
  // signature gate reports a healthy agent the network cannot reach at all —
  // the agent never even sees the request.
  it.each([401, 403])("FAIL on a bare %s — no Gjallar envelope is no proof of a gate", (status) => {
    expect(signatureGateVerdict(gate(status), true)).toEqual([
      "FAIL",
      "nobody — something in front of the agent refused us, not the agent itself",
    ]);
  });

  // An unsigned call can only ever trip missing_proof. Anything else means the
  // gate is answering before it gets that far, so a properly signed call from
  // the network would be refused too.
  it("FAIL when the gate refuses for any other reason", () => {
    expect(signatureGateVerdict(gate(401, "issuer_unresolved"), true)).toEqual([
      "FAIL",
      "the gate is misconfigured: issuer_unresolved",
    ]);
  });

  it("FAIL naming the reason and the status when an envelope arrives on another status", () => {
    expect(signatureGateVerdict(gate(429, "rate_limited"), true)).toEqual([
      "FAIL",
      "the gate is misconfigured: rate_limited (status 429)",
    ]);
  });

  it("WARN on 200 and names the env var that fixes it", () => {
    expect(signatureGateVerdict(gate(200), true)).toEqual([
      "WARN",
      "anyone on the internet — set GJALLAR_PUBLIC_URL to require signed calls",
    ]);
  });

  it.each([404, 500, 502, 302])("FAIL on any other status (%s)", (status) => {
    expect(signatureGateVerdict(gate(status), true)).toEqual(["FAIL", `status ${status}`]);
  });

  it("FAIL when neither the probe nor the card fetch got an answer", () => {
    expect(signatureGateVerdict(gate(null), false)).toEqual(["FAIL", "agent unreachable"]);
  });

  it("WARN when the probe got no answer but the card was fetched — a timeout, not an outage", () => {
    expect(signatureGateVerdict(gate(null), true)).toEqual([
      "WARN",
      "no answer in time — could not tell who is allowed to call it",
    ]);
  });
});

/** A response the way fetch hands one back. */
const jsonResponse = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

/** The strict gate's own refusal: it names the missing signature. */
const MISSING_PROOF_REFUSAL = {
  jsonrpc: "2.0",
  id: "verify-unsigned",
  error: {
    code: -32001,
    message: "request carried no invocationProof",
    data: { reason: "missing_proof" },
  },
};

describe("probeUnsignedSend", () => {
  it("POSTs one SendMessage with no invocation proof and returns the status", async () => {
    const calls: Array<[string, Record<string, unknown>, number]> = [];
    const status = await probeUnsignedSend("https://a.example.com/", async (url, body, t) => {
      calls.push([url, body, t]);
      return new Response(null, { status: 403 });
    });
    expect(status).toBe(403);
    expect(calls).toHaveLength(1);
    const [url, body, timeout] = calls[0]!;
    expect(url).toBe("https://a.example.com/a2a");
    expect(body).toEqual(unsignedSendPayload());
    expect(body["method"]).toBe("SendMessage");
    // A first send names no task: task ids are the agent's.
    expect("taskId" in (body["params"] as Record<string, Record<string, unknown>>)["message"]!).toBe(false);
    expect(JSON.stringify(body)).not.toContain("invocationProof");
    // Same transport budget as the message/send rung: on a warn-mode agent the
    // unsigned call reaches the same brain, so a tighter budget here would fail
    // handlers rung 2 just passed.
    expect(timeout).toBe(SEND_TIMEOUT_MS);
    expect(SEND_TIMEOUT_MS).toBe(30_000);
  });

  it.each([[unsignedSendPayload], [legacyUnsignedSendPayload]])("uses ids distinct from the smoke probe so transcripts can tell them apart (%o)", (build) => {
    const payload = build();
    expect(payload["id"]).toBe("verify-unsigned");
    const message = (payload["params"] as Record<string, Record<string, unknown>>)["message"]!;
    expect(message["messageId"]).not.toBe("verify-1");
  });

  it("builds the legacy body exactly as before, for the retry", () => {
    expect(legacyUnsignedSendPayload()).toEqual(
      buildLegacyMessageSendBody({
        message: "verify signature gate probe",
        taskId: "verify-unsigned-task",
        messageId: "verify-unsigned-1",
        rpcId: "verify-unsigned",
      }),
    );
  });

  it("returns null instead of throwing when the agent is unreachable", async () => {
    const status = await probeUnsignedSend("https://a.example.com", async () => {
      throw new TypeError("fetch failed");
    });
    expect(status).toBeNull();
  });
});

/**
 * An agent built before the 1.0 method names answers `SendMessage` with -32601
 * before any guard runs, so its signature gate is only reachable under the
 * legacy name. Without the retry, every old strict agent would read as
 * "something in front of the agent refused us".
 */
describe("probeGate — agents that predate the 1.0 method names", () => {
  const METHOD_NOT_FOUND = { jsonrpc: "2.0", id: "verify-unsigned", error: { code: -32601, message: "Method not found: SendMessage" } };

  it("re-sends under the legacy name after -32601, and reads the old gate's refusal", async () => {
    const sent: Array<Record<string, unknown>> = [];
    const probe = await probeGate("https://a.example.com", async (_url, body) => {
      sent.push(body);
      return body["method"] === "SendMessage"
        ? jsonResponse(200, METHOD_NOT_FOUND)
        : jsonResponse(401, MISSING_PROOF_REFUSAL);
    });
    expect(probe).toEqual({ status: 401, reason: "missing_proof" });
    expect(sent.map((b) => b["method"])).toEqual(["SendMessage", "message/send"]);
    expect(sent[1]).toEqual(legacyUnsignedSendPayload());
  });

  it("sends the legacy retry as a 1.0 client too", async () => {
    const headers: Array<Record<string, string> | undefined> = [];
    await probeGate("https://a.example.com", async (_url, body, _t, extra) => {
      headers.push(extra);
      return body["method"] === "SendMessage" ? jsonResponse(200, METHOD_NOT_FOUND) : jsonResponse(401, MISSING_PROOF_REFUSAL);
    });
    expect(headers).toEqual([{ "A2A-Version": "1.0" }, { "A2A-Version": "1.0" }]);
  });

  // -32601 alone means "never dispatched". Anything else may have run the
  // work, so re-sending it could run it twice.
  it.each<[string, () => Response]>([
    ["another JSON-RPC error", () => jsonResponse(200, { jsonrpc: "2.0", id: "x", error: { code: -32001, message: "no" } })],
    ["a result", () => jsonResponse(200, { jsonrpc: "2.0", id: "x", result: {} })],
    ["a 404 page", () => new Response("<html>404</html>", { status: 404 })],
    ["a non-JSON 200", () => new Response("OK", { status: 200 })],
    ["-32601 spelled as a string", () => jsonResponse(200, { error: { code: "-32601" } })],
  ])("does not retry on %s", async (_what, reply) => {
    let calls = 0;
    await probeGate("https://a.example.com", async () => {
      calls += 1;
      return reply();
    });
    expect(calls).toBe(1);
  });

  it("retries once at most", async () => {
    let calls = 0;
    const probe = await probeGate("https://a.example.com", async () => {
      calls += 1;
      return jsonResponse(200, METHOD_NOT_FOUND);
    });
    expect(calls).toBe(2);
    expect(probe).toEqual({ status: 200, reason: null });
  });
});

describe("probeGate — who turned the unsigned call away", () => {
  it("reads the reason the agent's own refusal names", async () => {
    const probe = await probeGate("https://a.example.com", async () =>
      jsonResponse(401, MISSING_PROOF_REFUSAL),
    );
    expect(probe).toEqual({ status: 401, reason: "missing_proof" });
  });

  // Whatever answered may be a proxy, a CDN or a stray web server: HTML, an
  // empty body, JSON of any shape. None of it is a Gjallar envelope, and that
  // is itself the finding — never an exception.
  it.each([
    ["an HTML page", "<html>401 Unauthorized</html>"],
    ["empty", ""],
    ["JSON that is not an object", "[1, 2]"],
    ["an error that is only a string", '{"error": "unsigned"}'],
    ["an error without data", '{"error": {"code": -32001}}'],
    ["data that is not an object", '{"error": {"data": "missing_proof"}}'],
    ["an empty reason", '{"error": {"data": {"reason": ""}}}'],
    ["a reason that is not a string", '{"error": {"data": {"reason": 7}}}'],
  ])("has no reason when the body is %s", async (_what, body) => {
    const probe = await probeGate("https://a.example.com", async () => new Response(body, { status: 401 }));
    expect(probe).toEqual({ status: 401, reason: null });
  });

  it("learns nothing when the agent cannot be reached", async () => {
    const probe = await probeGate("https://a.example.com", async () => {
      throw new TypeError("fetch failed");
    });
    expect(probe).toEqual({ status: null, reason: null });
  });

  // httpx reads the whole body before `post` returns, so in Python a body that
  // breaks off mid-read is no response at all — graded as a timeout or an
  // unreachable agent, never as a refusal whose reason went unread.
  it("learns nothing when the body breaks off before it is read", async () => {
    const probe = await probeGate("https://a.example.com", async () => ({
      status: 401,
      text: async () => {
        throw new TypeError("terminated");
      },
    }));
    expect(probe).toEqual({ status: null, reason: null });
  });
});

// --- cmdVerify: the rung in place -------------------------------------------

/**
 * A healthy agent whose response to an UNSIGNED message/send is configurable.
 * `"timeout"` models a warn-mode agent whose brain outlasts the transport
 * budget: the smoke probe answers, the unsigned probe aborts the way
 * `AbortSignal.timeout` would.
 */
function agentStub(baseOrigin: string, unsignedStatus: number | "timeout"): typeof fetch {
  const card = { gjallar: "1.0", name: "Bella", endpoints: { invoke: `${baseOrigin}/a2a` } };
  return (async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/.well-known/gjallar.json")) {
      return new Response(JSON.stringify(card), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    // The A2A card a healthy agent serves beside gjallar.json: it declares a
    // capability, so the card has a skill.
    if (url.endsWith(A2A_CARD_PATH)) {
      const declared = { ...card, description: "Bella.", capabilities: [{ id: "reservations", name: "Reservations" }] };
      return jsonResponse(200, buildA2ACard(declared as unknown as AgentCard));
    }
    if (url.endsWith("/a2a")) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      if (body["id"] === "verify-unsigned") {
        if (unsignedStatus === "timeout") {
          throw new DOMException("The operation was aborted due to timeout", "TimeoutError");
        }
        if (unsignedStatus === 200) {
          return jsonResponse(200, {
            jsonrpc: "2.0",
            id: body["id"],
            result: { artifacts: [{ parts: [{ text: "OK" }] }] },
          });
        }
        // Model the real refusal, not a placeholder: a Gjallar agent names the
        // missing signature in error.data.reason, and that naming is the only
        // thing separating its gate from a proxy that refuses everyone.
        const refusal = [401, 403].includes(unsignedStatus) ? MISSING_PROOF_REFUSAL : { error: "unsigned" };
        return jsonResponse(unsignedStatus, refusal);
      }
      if (body["method"] === "message/send") {
        return new Response(
          JSON.stringify({
            jsonrpc: "2.0",
            id: body["id"],
            result: { artifacts: [{ parts: [{ text: "hello", mediaType: "text/plain" }] }], taskId: "t" },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({
          jsonrpc: "2.0",
          id: body["id"],
          error: { code: -32601, message: "Method not found" },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    throw new Error(`unexpected fetch: ${url}`);
  }) as typeof fetch;
}

/** The check names in the order verify printed them. A name ends where the
 * padding before its detail begins — two spaces or more. */
const checkNames = (): string[] =>
  stdout()
    .split("\n")
    .filter((l) => /^ {2}\[[A-Z]{4}\] /.test(l))
    .map((l) => l.slice("  [PASS] ".length).split(/ {2,}/)[0]!);

describe("cmdVerify — signature gate rung", () => {
  it("PASSes a strict agent", async () => {
    vi.stubGlobal("fetch", agentStub("https://bella.example.com", 401));
    const rc = await cmdVerify({ url: "https://bella.example.com" });
    expect(stdout()).toContain("[PASS] who can call your agent");
    expect(rc).toBe(0);
  });

  it("WARNs an open agent, and verify still passes", async () => {
    vi.stubGlobal("fetch", agentStub("https://bella.example.com", 200));
    const rc = await cmdVerify({ url: "https://bella.example.com" });
    const out = stdout();
    expect(out).toContain("[WARN] who can call your agent");
    expect(out).toContain(UNSIGNED_ACCEPTED_HINT);
    expect(out).toContain("1 worth a look");
    expect(rc).toBe(0); // an unenforced gate is a warning, not a verify failure
  });

  it("FAILs verify on a status that is neither refusal nor answer", async () => {
    vi.stubGlobal("fetch", agentStub("https://bella.example.com", 500));
    const rc = await cmdVerify({ url: "https://bella.example.com" });
    expect(stdout()).toContain("[FAIL] who can call your agent");
    expect(rc).toBe(1);
  });

  it("WARNs when a slow warn-mode brain times out the probe, and verify still passes", async () => {
    // The smoke probe answered 200, so the agent is up; the unsigned probe
    // timing out inside the brain must not turn a passing verify into exit 1.
    vi.stubGlobal("fetch", agentStub("https://bella.example.com", "timeout"));
    const rc = await cmdVerify({ url: "https://bella.example.com" });
    const out = stdout();
    expect(out).toContain("[PASS] replies to a real message");
    expect(out).toContain("[WARN] who can call your agent");
    expect(out).toContain(UNSIGNED_TIMED_OUT_HINT);
    expect(out).not.toContain("agent unreachable");
    expect(rc).toBe(0);
  });

  it("runs after the other rungs, which keep their order", async () => {
    vi.stubGlobal("fetch", agentStub("https://bella.example.com", 401));
    await cmdVerify({ url: "https://bella.example.com" });
    expect(checkNames()).toEqual([
      "agent card loads",
      "replies to a real message",
      "answers registration's self-evaluation check",
      "speaks the Gjallar protocol",
      "served over HTTPS",
      "card points back to this same address",
      "A2A discovery card",
      "who can call your agent",
    ]);
  });
});

/**
 * An ABSENT `A2A-Version` header MEANS 0.3 under the spec's own rule, so an
 * unversioned probe is a 0.3 client. A strict 1.0 agent could then reject it on
 * VERSION grounds — and this probe exists to measure exactly one thing, whether
 * the agent refuses a caller who proved nothing. Two different refusals arriving
 * as the same status is the failure being prevented.
 */
describe("the gate probe introduces itself as a 1.0 client", () => {
  it("sends A2A-Version: 1.0", async () => {
    let seen: Record<string, string> | undefined;
    await probeUnsignedSend("https://a.example.com", async (_u, _b, _t, headers) => {
      seen = headers;
      return new Response(null, { status: 401 });
    });
    expect(seen).toEqual({ "A2A-Version": "1.0" });
  });
});

// --- the self-evaluation rung -------------------------------------------------
//
// Registration's reachability check sends message/send with the literal text
// `probe` flagged intent=self_evaluate, and fails the agent on a non-200, a
// non-JSON body or a JSON-RPC error. The SDK routes that flagged message to
// `evalLlm` (the main handler when none is registered). The smoke probe carries
// no intent, so an evaluator that threw used to pass verify and then fail
// registration.

const EVAL_NAME = "answers registration's self-evaluation check";

const rpcReply = (member: Record<string, unknown>): string =>
  JSON.stringify({ jsonrpc: "2.0", id: "probe", ...member });

describe("selfEvaluationPayload", () => {
  it("is registration's probe body without the proof", () => {
    const payload = selfEvaluationPayload();
    // What registration's probe sends first, minus the signature: a 1.0 first
    // send, which names no task.
    expect(payload).toEqual(
      buildSendMessageBody({
        message: "probe",
        messageId: "probe",
        rpcId: "probe",
        gjallarMeta: { intent: "self_evaluate" },
      }),
    );
    expect(JSON.stringify(payload)).not.toContain("invocationProof");
  });

  it("is registration's legacy probe body for the retry", () => {
    const payload = legacySelfEvaluationPayload();
    const message = (payload["params"] as Record<string, Record<string, unknown>>)["message"]!;
    expect(payload).toEqual(
      buildLegacyMessageSendBody({
        message: "probe",
        taskId: String(message["taskId"]),
        messageId: "probe",
        rpcId: "probe",
        gjallarMeta: { intent: "self_evaluate" },
      }),
    );
  });

  it("mints a fresh task id per legacy call, like registration", () => {
    const taskId = (): string =>
      String(
        (legacySelfEvaluationPayload()["params"] as Record<string, Record<string, unknown>>)["message"]![
          "taskId"
        ],
      );
    const [first, second] = [taskId(), taskId()];
    const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
    expect(first).toMatch(uuid);
    expect(second).toMatch(uuid);
    expect(first).not.toBe(second);
  });
});

describe("selfEvaluationVerdict — graded as registration grades it", () => {
  const gateRefusal = rpcReply({
    error: {
      code: -32001,
      message: "request carried no invocationProof",
      data: { reason: "missing_proof" },
    },
  });

  it.each([401, 403])("SKIP on %s when the agent's own gate names the missing signature", (status) => {
    expect(selfEvaluationVerdict(status, gateRefusal)).toEqual(["SKIP", REPLY_UNTESTED_HINT]);
  });

  // A bare 401/403 does not name the missing signature, so it is not the
  // agent's gate turning verify away — registration fails it like any other.
  it.each([401, 403, 404, 500])("FAIL on any other non-200 (%s)", (status) => {
    expect(selfEvaluationVerdict(status, JSON.stringify({ error: "nope" }))).toEqual([
      "FAIL",
      `status ${status}`,
    ]);
  });

  it("FAIL on a body that is not JSON", () => {
    const [status, detail] = selfEvaluationVerdict(200, "<html>hi</html>");
    expect(status).toBe("FAIL");
    expect(detail.startsWith("non-JSON response: ")).toBe(true);
  });

  it.each<[unknown, string]>([
    [
      { code: -32000, message: "Internal handler error (RuntimeError)" },
      "JSON-RPC error -32000: Internal handler error (RuntimeError)",
    ],
    [{ message: "boom" }, "JSON-RPC error: boom"],
    [{ code: -32000 }, "JSON-RPC error -32000"],
    ["boom", "JSON-RPC error: boom"],
  ])("FAIL on JSON-RPC error %j, saying registration would too", (error, label) => {
    expect(selfEvaluationVerdict(200, rpcReply({ error }))).toEqual([
      "FAIL",
      `${label} — registration fails an agent that errors on this check`,
    ]);
  });

  it("PASS on a result", () => {
    const reply = rpcReply({ result: { artifacts: [{ parts: [{ text: "{}" }] }] } });
    expect(selfEvaluationVerdict(200, reply)).toEqual(["PASS", ""]);
  });

  // Registration reads `if rpc_error:` and nothing else — Python truthiness —
  // so an empty error member is no error to it. The reply's shape is rung 2's
  // question.
  it.each<unknown>([null, {}, "", 0])("PASS on an error member registration reads as none (%j)", (error) => {
    expect(selfEvaluationVerdict(200, rpcReply({ error }))).toEqual(["PASS", ""]);
  });
});

describe("cmdVerify — self-evaluation rung placement and budget", () => {
  it("runs right after the smoke probe", async () => {
    vi.stubGlobal("fetch", agentStub("https://bella.example.com", 401));
    await cmdVerify({ url: "https://bella.example.com" });
    expect(checkNames().slice(1, 3)).toEqual(["replies to a real message", EVAL_NAME]);
  });

  it("gives up when registration does (gjallar_evaluate_timeout, 20 s)", async () => {
    const timeouts = vi.spyOn(AbortSignal, "timeout");
    vi.stubGlobal("fetch", agentStub("http://localhost:8080", 401));
    await cmdVerify({ url: "http://localhost:8080" });
    expect(EVAL_TIMEOUT_MS).toBe(20_000);
    expect(timeouts).toHaveBeenCalledWith(EVAL_TIMEOUT_MS);
  });
});

/**
 * Run `cmdVerify` against a real SDK agent on an ephemeral port.
 *
 * With `publicBase`, verify is pointed at that URL and every request it makes
 * is delivered to the local server instead — the agent's card names its public
 * URL, as a deployed agent's does, so the origin check sees what production
 * would. Python's twin gets the same effect from Starlette's TestClient.
 */
async function verifyAgainst(agent: GjallarAgent, publicBase?: string): Promise<number> {
  const server = createGjallarApp(agent).listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  const local = `http://127.0.0.1:${port}`;
  if (publicBase !== undefined) {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", ((input: string | URL, init?: RequestInit) =>
      realFetch(String(input).replace(publicBase, local), init)) as typeof fetch);
  }
  try {
    return await cmdVerify({ url: publicBase ?? local });
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

const lineFor = (name: string): string =>
  stdout()
    .split("\n")
    .find((l) => l.includes(`] ${name}`)) ?? "";
const evalLine = (): string => lineFor(EVAL_NAME);

describe("cmdVerify — self-evaluation rung against a real agent", () => {
  it("FAILs (exit 1) when evalLlm throws, though the handler answers", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const evaluated: string[] = [];
    const agent = buildAgent({
      name: "Bella",
      capabilities: ["reservations"],
      handler: () => "a table for four",
      evalLlm: (m) => {
        evaluated.push(m);
        throw new Error("the evaluator is broken");
      },
    });
    const rc = await verifyAgainst(agent);
    // The unflagged smoke probe never reaches evalLlm, so it still passes.
    expect(stdout()).toContain("[PASS] replies to a real message");
    expect(evalLine().trim()).toMatch(/^\[FAIL\] /);
    expect(evalLine()).toContain("registration fails an agent that errors on this check");
    expect(evaluated).toEqual(["probe"]);
    expect(stdout()).not.toContain("ready to publish");
    expect(rc).toBe(1);
  });

  it("PASSes when evalLlm answers", async () => {
    const evaluated: string[] = [];
    const agent = buildAgent({
      name: "Bella",
      capabilities: ["reservations"],
      handler: () => "a table for four",
      evalLlm: (m) => {
        evaluated.push(m);
        return '{"confidence": 0.9, "can_handle": true}';
      },
    });
    const rc = await verifyAgainst(agent);
    expect(stdout()).toContain(`[PASS] ${EVAL_NAME}`);
    expect(evaluated).toEqual(["probe"]);
    expect(rc).toBe(0);
  });

  it("PASSes on the main handler when no evalLlm is registered", async () => {
    const received: string[] = [];
    const agent = buildAgent({
      name: "Bella",
      capabilities: ["reservations"],
      handler: (m) => {
        received.push(m);
        return "a table for four";
      },
    });
    const rc = await verifyAgainst(agent);
    expect(stdout()).toContain(`[PASS] ${EVAL_NAME}`);
    expect(received).toContain("probe");
    expect(rc).toBe(0);
  });

  // A correctly configured production agent: GJALLAR_PUBLIC_URL set, so its
  // gate refuses every unsigned call and names the missing signature. verify
  // holds no signing key, so neither the handler nor evalLlm is reachable from
  // here — untested, not broken, and verify must not fail the agent for it.
  it("leaves a signed-only agent's reply and self-evaluation untested, and passes it", async () => {
    const base = "https://bella.example.com";
    const evaluated: string[] = [];
    const agent = buildAgent({
      name: "Bella",
      capabilities: ["reservations"],
      handler: () => "a table for four",
      evalLlm: (m) => {
        evaluated.push(m);
        return "{}";
      },
      publicUrl: base,
    });
    const rc = await verifyAgainst(agent, base);
    expect(lineFor("replies to a real message")).toMatch(
      /^ {2}\[SKIP\] replies to a real message +NOT TESTED — this agent only accepts signed calls$/,
    );
    expect(evalLine().trim()).toMatch(/^\[SKIP\] /);
    expect(evalLine()).toContain(REPLY_UNTESTED_HINT);
    expect(evaluated).toEqual([]); // the gate turned the unsigned probe away before evalLlm
    expect(stdout()).toContain("2 not tested");
    expect(rc).toBe(0);
  });
});

/**
 * Which dialect verify speaks to which agent (design R2). An agent on this
 * SDK answers `SendMessage`, so verify never needs the legacy name for it; an
 * agent that predates the 1.0 names is reached through the retry, rung by
 * rung, and grades exactly as it did before.
 */
describe("cmdVerify — the 1.0 method names", () => {
  /** Record the JSON-RPC method of every /a2a request verify makes. */
  function recordMethods(): string[] {
    const methods: string[] = [];
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", ((input: string | URL, init?: RequestInit) => {
      if (String(input).endsWith("/a2a")) methods.push(String(JSON.parse(String(init?.body))["method"]));
      return realFetch(input, init);
    }) as typeof fetch);
    return methods;
  }

  it("reaches an agent on this SDK in the 1.0 dialect only, and passes it", async () => {
    const methods = recordMethods();
    const agent = buildAgent({ name: "Bella", capabilities: ["reservations"], handler: () => "a table for four" });
    const rc = await verifyAgainst(agent);
    expect(stdout()).toContain("[PASS] replies to a real message");
    expect(stdout()).toContain(`[PASS] ${EVAL_NAME}`);
    expect(methods).toEqual(["SendMessage", "SendMessage", "nonexistent/foo", "SendMessage"]);
    expect(rc).toBe(0);
  });

  it("reaches an agent that predates the 1.0 names through the legacy retry", async () => {
    const sent: string[] = [];
    const stub = agentStub("https://bella.example.com", 401);
    vi.stubGlobal("fetch", (async (input: string | URL, init?: RequestInit) => {
      if (String(input).endsWith("/a2a")) {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        sent.push(`${String(body["id"])} ${String(body["method"])}`);
      }
      return stub(input, init);
    }) as typeof fetch);
    const rc = await cmdVerify({ url: "https://bella.example.com" });
    expect(sent).toEqual([
      "verify-msg SendMessage",
      "verify-msg message/send",
      "probe SendMessage",
      "probe message/send",
      "verify-unk nonexistent/foo",
      // The stub's gate refuses its unsigned probe whatever the method, as a
      // 1.0 agent's does, so no retry is needed to see it.
      "verify-unsigned SendMessage",
    ]);
    expect(stdout()).toContain("[PASS] replies to a real message");
    expect(stdout()).toContain("[PASS] who can call your agent");
    expect(rc).toBe(0);
  });

  /** The official a2a-sdk's `msg:` branch: SendMessageResponse's message arm. */
  it("reads a reply the agent sent as a wrapped Message", async () => {
    const card = { gjallar: "1.0", name: "Bella", endpoints: { invoke: "https://bella.example.com/a2a" } };
    vi.stubGlobal("fetch", (async (input: string | URL, init?: RequestInit) => {
      if (String(input).endsWith("/.well-known/gjallar.json")) return jsonResponse(200, card);
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      if (body["id"] === "verify-unsigned") return jsonResponse(401, MISSING_PROOF_REFUSAL);
      return jsonResponse(200, {
        jsonrpc: "2.0",
        id: body["id"],
        result: { message: { messageId: "m", role: "ROLE_AGENT", parts: [{ text: "hello" }] } },
      });
    }) as typeof fetch);
    await cmdVerify({ url: "https://bella.example.com" });
    expect(lineFor("replies to a real message")).toContain("[PASS] replies to a real message");
    expect(lineFor("replies to a real message")).toContain("(5 chars back)");
  });
});
