/**
 * Run capability probes against a live agent over the real `/a2a` wire and
 * drive the capability state machine.
 *
 * The harness — not the declarer — owns the `PASSING` transition (lecture-08/09):
 * a probe must actually run end-to-end and assert true. Probe outcomes carry an
 * actionable What/Why/Fix surface (lecture-09/10), and the report is persisted as
 * a durable, diffable evidence artifact (lecture-03/08).
 *
 * Port of `gjallar/_probe_runner.py` — behavior-identical, including the
 * guard-rejection detection and the targeted `missing_proof` fix message.
 */

import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { CapabilityState } from "./capabilities.js";
import type { Probe } from "./capabilities.js";
import { pyJsonDumps } from "./pyjson.js";

/**
 * Minimal port of Python's `repr()` for strings so probe What/Why/Fix details
 * match the Python SDK verbatim (e.g. `probe for 'res' expected: ...`).
 */
function pyRepr(s: string): string {
  let body = "";
  for (const ch of s) {
    if (ch === "\\") body += "\\\\";
    else if (ch === "\n") body += "\\n";
    else if (ch === "\r") body += "\\r";
    else if (ch === "\t") body += "\\t";
    else body += ch;
  }
  if (body.includes("'") && !body.includes('"')) {
    return `"${body}"`;
  }
  return `'${body.replace(/'/g, "\\'")}'`;
}

function isDict(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** The minimal structural shape `runProbes` needs — both `CapabilitySpec` and
 * `Action` satisfy it (duck-typed, exactly like the Python runner). */
export interface ProbeableSpec {
  readonly probe: Probe | null;
}

/** The `post` callable: takes the JSON-RPC body, returns the parsed JSON
 * response (sync or async — the runner awaits either way). */
export type ProbePost = (body: Record<string, unknown>) => unknown;

/** One probe outcome. Frozen (all fields readonly), like Python's dataclass. */
export class ProbeResult {
  readonly id: string;
  readonly state: CapabilityState;
  readonly probeInput: string;
  readonly assertion: string;
  readonly detail: string;
  readonly what: string;
  readonly why: string;
  readonly fix: string;

  constructor(init: {
    id: string;
    state: CapabilityState;
    probeInput: string;
    assertion: string;
    detail: string;
    what?: string;
    why?: string;
    fix?: string;
  }) {
    this.id = init.id;
    this.state = init.state;
    this.probeInput = init.probeInput;
    this.assertion = init.assertion;
    this.detail = init.detail;
    this.what = init.what ?? "";
    this.why = init.why ?? "";
    this.fix = init.fix ?? "";
  }
}

/** The full probe run. `passed` requires at least one result AND all passing. */
export class ProbeReport {
  readonly results: readonly ProbeResult[];
  readonly requestId: string;

  constructor(init: { results?: readonly ProbeResult[]; requestId?: string } = {}) {
    this.results = init.results ?? [];
    this.requestId = init.requestId ?? "";
  }

  get passed(): boolean {
    return (
      this.results.length > 0 &&
      this.results.every((r) => r.state === CapabilityState.PASSING)
    );
  }
}

function a2aBody(text: string): Record<string, unknown> {
  return {
    jsonrpc: "2.0",
    id: "probe",
    method: "message/send",
    params: {
      message: {
        messageId: "probe-1",
        role: "user",
        parts: [{ kind: "text", text }],
        kind: "message",
      },
    },
  };
}

interface GuardInfo {
  reason: string;
  what: string;
  why: string;
  fix: string;
}

/**
 * Detect a harness-guard rejection envelope so the probe report can say
 * "the guard rejected the probe" instead of diffing the error JSON against
 * the expected reply (a baffling failure: 'expected to contain confirm' vs
 * a -32001 envelope). Matters most for the signature gate: probes are
 * UNSIGNED (only the Gjallar network holds the issuer key), so an agent in
 * strict mode 401-rejects every probe before its handler runs.
 */
function guardRejection(resp: unknown): GuardInfo | null {
  if (!isDict(resp)) return null;
  const err = resp["error"];
  if (isDict(err)) {
    // JSON-RPC envelope from /a2a: error.data carries reason/why/fix.
    const data = isDict(err["data"]) ? err["data"] : {};
    if (data["reason"]) {
      return {
        reason: String(data["reason"]),
        what: String(err["message"] ?? ""),
        why: String(data["why"] ?? ""),
        fix: String(data["fix"] ?? ""),
      };
    }
  } else if (err !== undefined && err !== null && resp["reason"]) {
    // Direct-shape guard envelope: {"error", "reason", "why", "fix"}.
    return {
      reason: String(resp["reason"]),
      what: String(err),
      why: String(resp["why"] ?? ""),
      fix: String(resp["fix"] ?? ""),
    };
  }
  return null;
}

/**
 * FAILING result for a probe the harness guard rejected — the handler
 * never ran, so the What/Why/Fix must point at the guard, not the handler.
 */
function guardProbeResult(capId: string, probe: Probe, guard: GuardInfo): ProbeResult {
  let fix: string;
  if (guard.reason === "missing_proof") {
    fix =
      "the agent enforces signatures (strict mode) and these probes " +
      "are unsigned — probe BEFORE enabling strict, probe in-process " +
      "via agent.verifyCapabilities({post}) against createApp(), " +
      "or temporarily set signature_mode='warn'";
  } else {
    fix = guard.fix || `resolve the ${guard.reason} rejection, then re-run the probe`;
  }
  return new ProbeResult({
    id: capId,
    state: CapabilityState.FAILING,
    probeInput: probe.exampleInput,
    assertion: probe.expect.kind,
    detail: `harness guard rejected the probe (${guard.reason})`,
    what:
      `probe for ${pyRepr(capId)} was rejected by the agent's ` +
      `${guard.reason} guard — the handler never ran`,
    why:
      guard.why ||
      guard.what ||
      "the guard pipeline rejected the request before the handler",
    fix,
  });
}

function extractReply(resp: unknown): string {
  try {
    const result = (resp as Record<string, unknown>)["result"] as Record<string, unknown>;
    const artifacts = result["artifacts"] as Array<Record<string, unknown>>;
    const first = artifacts[0] as Record<string, unknown>;
    const parts = first["parts"];
    if (!Array.isArray(parts)) throw new TypeError("parts is not a list");
    return parts.map((p) => (isDict(p) ? String(p["text"] ?? "") : "")).join("");
  } catch {
    // Direct-shape `{"response": ...}` or an error envelope.
    if (isDict(resp) && "response" in resp) {
      return String(resp["response"]);
    }
    // pyJsonDumps, not JSON.stringify: probe assertions run against this
    // fallback text, so it must match Python's json.dumps(resp) byte-for-byte.
    return resp === undefined ? String(resp) : pyJsonDumps(resp);
  }
}

/**
 * Run each capability's probe via `post` (a callable taking the JSON-RPC body
 * and returning the parsed JSON response) and return a {@link ProbeReport}.
 */
export async function runProbes(
  specs: Record<string, ProbeableSpec>,
  opts: { post: ProbePost; requestId?: string },
): Promise<ProbeReport> {
  const results: ProbeResult[] = [];
  for (const [capId, spec] of Object.entries(specs)) {
    if (spec.probe === null) {
      results.push(
        new ProbeResult({
          id: capId,
          state: CapabilityState.UNVERIFIABLE,
          probeInput: "",
          assertion: "(none)",
          detail: "no probe declared",
          what: `capability ${pyRepr(capId)} declares no probe`,
          why: "it can never be proven and cannot reach 'passing'",
          fix: `add probe=Probe(example_input=..., expect=...) to capability ${pyRepr(capId)}`,
        }),
      );
      continue;
    }
    const probe = spec.probe;
    const resp: unknown = await opts.post(a2aBody(probe.exampleInput));
    const guard = guardRejection(resp);
    if (guard !== null) {
      results.push(guardProbeResult(capId, probe, guard));
      continue;
    }
    const reply = extractReply(resp);
    const [ok, detail] = probe.expect.check(reply);
    if (ok) {
      results.push(
        new ProbeResult({
          id: capId,
          state: CapabilityState.PASSING,
          probeInput: probe.exampleInput,
          assertion: probe.expect.kind,
          detail,
        }),
      );
    } else {
      results.push(
        new ProbeResult({
          id: capId,
          state: CapabilityState.FAILING,
          probeInput: probe.exampleInput,
          assertion: probe.expect.kind,
          detail,
          what: `probe for ${pyRepr(capId)} expected: ${detail}`,
          why: `the live reply was: ${pyRepr(reply.slice(0, 200))}`,
          fix: `fix the handler so ${pyRepr(capId)} satisfies its probe, or correct the probe`,
        }),
      );
    }
  }
  return new ProbeReport({ results, requestId: opts.requestId ?? "" });
}

/**
 * Write a durable, diffable probe-evidence artifact to
 * `<root>/.gjallar/probe_report.json`. `generatedAt` is caller-owned
 * (timestamps are passed in, not minted here). Returns the report path.
 */
export function writeReport(
  report: ProbeReport,
  opts: { root?: string; generatedAt: string },
): string {
  const outDir = join(opts.root ?? ".", ".gjallar");
  mkdirSync(outDir, { recursive: true });
  const out = join(outDir, "probe_report.json");
  const payload = {
    generated_at: opts.generatedAt,
    request_id: report.requestId,
    passed: report.passed,
    results: report.results.map((r) => ({
      id: r.id,
      state: r.state,
      probe_input: r.probeInput,
      assertion: r.assertion,
      detail: r.detail,
      what: r.what,
      why: r.why,
      fix: r.fix,
    })),
  };
  // Atomic replace, same as Python's tmp-write + os.replace: a crash mid-write
  // never leaves a truncated report where a valid one used to be.
  const tmp = `${out}.tmp`;
  writeFileSync(tmp, JSON.stringify(payload, null, 2));
  renameSync(tmp, out);
  return out;
}
