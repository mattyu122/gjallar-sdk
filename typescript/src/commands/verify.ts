/**
 * `gjallar verify` — probe a running agent for Gjallar unified-contract
 * compliance. Mirrors the registration-time probes in gjallar-api's
 * registration.py so a verify-passing agent is also a registration-passing
 * agent. Port of the Python SDK's `_verify_cmd.py`.
 */

import { realpathSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

import { ensureLogin } from "../account-gate.js";
import { CapabilityState } from "../capabilities.js";
import { runProbes, writeReport } from "../probes.js";
import type { ProbePost, ProbeableSpec } from "../probes.js";
import {
  CARD_FAIL_S,
  CARD_OK_S,
  CARD_WARN_S,
  excLabel,
  isDict,
  isLocalhost,
  origin,
  postJson,
  print,
  pyRepr,
  shellQuote,
  stripTrailingSlashes,
} from "../cli-shared.js";

// ===========================================================================
// gjallar verify
// ===========================================================================

export interface VerifyArgs {
  url: string;
  probes?: boolean;
  probesFrom?: string | null;
}

/** Shared recording surface handed to each verify probe. */
interface VerifyProbeCtx {
  /** Record + print one check result. */
  emit(status: string, name: string, detail?: string): void;
  /** Note whether a response was an HTML 404 (the port-collision tell). */
  noteHtml404(response: Response): void;
}

/**
 * Probe 1 — the agent card. Returns the parsed card on any non-FAIL outcome
 * (so the origin check can run), or null when the card is unusable.
 */
async function probeCardFetch(
  base: string,
  ctx: VerifyProbeCtx,
): Promise<Record<string, unknown> | null> {
  try {
    const t0 = performance.now();
    const r = await fetch(`${base}/.well-known/gjallar.json`, {
      signal: AbortSignal.timeout((CARD_FAIL_S + 1) * 1000),
    });
    const text = await r.text();
    const elapsed = (performance.now() - t0) / 1000;
    ctx.noteHtml404(r);
    if (r.status !== 200) {
      ctx.emit("FAIL", "card fetch", `(${elapsed.toFixed(1)}s) status ${r.status}`);
      return null;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch (exc) {
      ctx.emit("FAIL", "card fetch", `(${elapsed.toFixed(1)}s) invalid JSON: ${excLabel(exc)}`);
      return null;
    }
    const endpoints = isDict(parsed) ? parsed["endpoints"] : undefined;
    if (!isDict(parsed) || !isDict(endpoints) || !("invoke" in endpoints)) {
      ctx.emit("FAIL", "card fetch", "(missing endpoints.invoke)");
      return null;
    }
    if (elapsed > CARD_FAIL_S) {
      ctx.emit(
        "FAIL",
        "card fetch",
        `(${elapsed.toFixed(1)}s - exceeds ${CARD_FAIL_S.toFixed(1)}s budget)`,
      );
      return null;
    }
    if (elapsed > CARD_WARN_S) {
      ctx.emit("WARN", "card fetch", `(${elapsed.toFixed(1)}s - slow)`);
    } else if (elapsed > CARD_OK_S) {
      ctx.emit("WARN", "card fetch", `(${elapsed.toFixed(1)}s)`);
    } else {
      ctx.emit("PASS", "card fetch", `(${elapsed.toFixed(1)}s)`);
    }
    return parsed;
  } catch (exc) {
    ctx.emit("FAIL", "card fetch", excLabel(exc));
    return null;
  }
}

/** Probe 2 — a real `message/send` round trip through the agent's handler. */
async function probeMessageSend(base: string, ctx: VerifyProbeCtx): Promise<void> {
  try {
    const r = await postJson(
      `${base}/a2a`,
      {
        jsonrpc: "2.0",
        id: "verify-msg",
        method: "message/send",
        params: {
          message: {
            messageId: "verify-1",
            role: "user",
            parts: [{ kind: "text", text: "verify smoke probe" }],
            kind: "message",
          },
        },
      },
      30_000,
    );
    const text = await r.text();
    ctx.noteHtml404(r);
    if (r.status !== 200) {
      ctx.emit("FAIL", "message/send", `status ${r.status}`);
      return;
    }
    // Defensive JSON parse: a 200 OK can still carry an HTML body if the
    // operator pointed verify at the wrong port (e.g., a stray dev server).
    // Don't let that crash the CLI.
    let body: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(text);
      body = isDict(parsed) ? parsed : {};
    } catch (exc) {
      ctx.emit("FAIL", "message/send", `non-JSON response: ${excLabel(exc)}`);
      return;
    }
    if (body["jsonrpc"] !== "2.0") {
      ctx.emit("FAIL", "message/send", "response not JSON-RPC 2.0");
    } else if ("error" in body) {
      const err = isDict(body["error"]) ? body["error"] : {};
      ctx.emit("FAIL", "message/send", `JSON-RPC error ${err["code"]}: ${err["message"]}`);
    } else if (!("result" in body)) {
      ctx.emit("FAIL", "message/send", "response has neither result nor error");
    } else {
      ctx.emit("PASS", "message/send", "");
    }
  } catch (exc) {
    ctx.emit("FAIL", "message/send", excLabel(exc));
  }
}

/**
 * Probe 3 — an unknown JSON-RPC method must answer HTTP 200 with a -32601
 * error body. A non-200 here means there is no JSON-RPC server at this URL at
 * all (most often the operator's agent isn't running and something else is
 * answering — Vite, an nginx default, a different dev server).
 */
async function probeUnknownMethod(base: string, ctx: VerifyProbeCtx): Promise<void> {
  const NAME = "unknown-method returns -32601";
  try {
    const r = await postJson(
      `${base}/a2a`,
      { jsonrpc: "2.0", id: "verify-unk", method: "nonexistent/foo" },
      10_000,
    );
    const text = await r.text();
    ctx.noteHtml404(r);
    if (r.status !== 200) {
      ctx.emit("FAIL", NAME, `status ${r.status} (expected 200 with JSON-RPC error body)`);
      return;
    }
    let body: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(text);
      body = isDict(parsed) ? parsed : {};
    } catch (exc) {
      ctx.emit("FAIL", NAME, `non-JSON response: ${excLabel(exc)}`);
      return;
    }
    const err = isDict(body["error"]) ? body["error"] : {};
    if (err["code"] === -32601) {
      ctx.emit("PASS", NAME, "");
    } else {
      ctx.emit("FAIL", NAME, `got ${JSON.stringify(body)}`);
    }
  } catch (exc) {
    ctx.emit("FAIL", NAME, excLabel(exc));
  }
}

/** Probe 4 — transport security, and that the card points at its own origin. */
function probeTransportAndOrigin(
  base: string,
  cardBody: Record<string, unknown> | null,
  ctx: VerifyProbeCtx,
): void {
  if (isLocalhost(base)) {
    ctx.emit("PASS", "HTTPS check skipped (localhost)", "");
  } else if (!base.startsWith("https://")) {
    ctx.emit("FAIL", "HTTPS required for remote agents", "");
  } else {
    ctx.emit("PASS", "HTTPS check", "");
  }

  if (cardBody === null) return;
  const endpoints = cardBody["endpoints"] as Record<string, unknown>;
  const invokeUrl = String(endpoints["invoke"]);
  if (origin(invokeUrl) !== origin(base)) {
    ctx.emit(
      "FAIL",
      "card origin matches invoke origin",
      `card_url=${origin(base)} invoke=${origin(invokeUrl)}`,
    );
  } else {
    ctx.emit("PASS", "card origin matches invoke origin", "");
  }
}

/**
 * When card fetch + message/send BOTH fail with the most common symptom
 * (non-200 / non-JSON), the operator's agent almost certainly isn't running at
 * the URL they passed. Print an actionable hint instead of leaving them to
 * puzzle out the trace.
 *
 * Distinguishes "nothing on port" (fetch failure) from "wrong server on port"
 * (a real HTTP 404 with an HTML body — a process IS there, it just isn't the
 * agent), because the fixes differ: start the agent vs. find and kill the
 * squatter first.
 */
function printAgentNotRunningHint(
  base: string,
  results: ReadonlyArray<[status: string, name: string, detail: string]>,
  html404Seen: readonly boolean[],
): void {
  const cardFailed = results.some(([s, name]) => s === "FAIL" && name.includes("card fetch"));
  const invokeFailed = results.some(([s, name]) => s === "FAIL" && name === "message/send");
  if (!cardFailed || !invokeFailed) return;

  print();
  const baseQ = shellQuote(base);
  let displayPort = 8080;
  try {
    const p = new URL(base).port;
    if (p) displayPort = Number(p);
  } catch {
    /* keep default */
  }

  if (html404Seen.some(Boolean)) {
    print(`  hint: a process IS listening at ${base}, but it's NOT your agent.`);
    print("        every probe got HTTP 404 with an HTML body — that's a");
    print("        web server / proxy / stale dev server, not a Gjallar agent.");
    print();
    print("        find the squatter and kill it (or use a different port):");
    print(`          lsof -i :${displayPort}                # what's on the port?`);
    print("          kill <pid>                   # stop the squatter");
    print("          # then in your agent's directory:");
    print("          node main.js");
    print();
    print("        prefer to use a different port for your agent?");
    print("          PORT=8081 node main.js                # in agent terminal");
    print("          gjallar verify http://localhost:8081  # in this terminal");
  } else {
    print(`  hint: nothing Gjallar-shaped is responding at ${base}.`);
    print("        your agent runs as a long-lived foreground process — if");
    print("        you closed that terminal or Ctrl-C'd it, the agent died.");
    print();
    print("        in your agent's project directory, open a SECOND terminal");
    print("        and start it there (leave it running):");
    print("          node main.js                 # or node gjallar_deploy.js");
    print();
    print("        single-terminal alternative (background the process):");
    print("          node main.js > /tmp/agent.log 2>&1 &");
    print(`          sleep 2 && gjallar verify ${baseQ}`);
  }
}

/** Probe a running agent against the unified Gjallar contract. */
export async function cmdVerify(args: VerifyArgs): Promise<number> {
  // Account-gated even though everything below is local — see account-gate.ts
  // for what that costs (no fully-offline runs; CI needs GJALLAR_API_TOKEN).
  if (!(await ensureLogin("gjallar verify"))) return 1;

  const base = stripTrailingSlashes(args.url);
  print(`\n  gjallar verify · ${base}`);
  print("  ───────────────────────────────────────────────");

  const results: Array<[status: string, name: string, detail: string]> = [];

  // Track per-probe "the response was an HTML 404" so the end-of-run hint can
  // distinguish "no server" from "wrong server on port".
  // Fetch failure on a probe → nothing on the port (false here).
  // 404 + content-type:text/html → some other web app on the port (true).
  // 404 + JSON body → a JSON API that doesn't speak Gjallar (false; that's a
  // different problem the user will figure out from the message).
  const html404Seen: boolean[] = [];

  const emit = (status: string, name: string, detail = ""): void => {
    results.push([status, name, detail]);
    let line = `  [${status}] ${name}`;
    if (detail) line = `${line} ${detail}`;
    print(line);
  };

  /** Record whether the response was an HTML 404 (port-collision tell). */
  const noteHtml404 = (response: Response): void => {
    try {
      const isHtml = (response.headers.get("content-type") ?? "")
        .toLowerCase()
        .includes("text/html");
      html404Seen.push(response.status === 404 && isHtml);
    } catch {
      // never let bookkeeping break verify
      html404Seen.push(false);
    }
  };

  const ctx: VerifyProbeCtx = { emit, noteHtml404 };
  const cardBody = await probeCardFetch(base, ctx);
  await probeMessageSend(base, ctx);
  await probeUnknownMethod(base, ctx);
  probeTransportAndOrigin(base, cardBody, ctx);

  const nPass = results.filter(([s]) => s === "PASS").length;
  const nWarn = results.filter(([s]) => s === "WARN").length;
  const nFail = results.filter(([s]) => s === "FAIL").length;
  print();
  print(`verify: ${nPass} passed, ${nWarn} warned, ${nFail} failed`);

  printAgentNotRunningHint(base, results, html404Seen);

  const shapeRc = nFail === 0 ? 0 : 1;

  // Behavioral probes (opt-in via --probes). Additive: runs after the shape
  // checks above. A probe FAILING makes verify exit non-zero even if every
  // shape check passed — "the server is up" is not the same as "it does what
  // it claims" (lecture-09/10).
  const target = args.probesFrom ?? null;
  if (args.probes || target) {
    const probeRc = await runProbesSection(base, target ?? "auto");
    if (probeRc !== 0) return probeRc;
  }

  return shapeRc;
}

/** Resolve the agent's capability specs and probe the live agent end-to-end. */
async function runProbesSection(base: string, target: string): Promise<number> {
  let specs: Record<string, ProbeableSpec>;
  try {
    specs = await resolveSpecs(target);
  } catch (exc) {
    // bad --probes-from target, report cleanly
    print(`\n  --probes: could not import the agent from ${pyRepr(target)}: ${excLabel(exc)}`);
    print("  pass --probes-from FILE#EXPORT pointing at your built agent.");
    return 1;
  }
  if (Object.keys(specs).length === 0) {
    print("\n  no capability probes declared (nothing to verify --probes).");
    print("  declare CapabilitySpec(id=..., probe=Probe(...)) to make capabilities provable.");
    print("  (the wire Capability model cannot carry a probe — it would be silently dropped.)");
    return 0;
  }

  const post: ProbePost = async (body) => {
    const r = await postJson(`${base}/a2a`, body, 30_000);
    return (await r.json()) as unknown;
  };

  print("\n  capability        probe                              state");
  print("  ───────────────────────────────────────────────────────────");
  const report = await runProbes(specs, { post });
  const marks: Record<string, string> = {
    passing: "✓ passing",
    failing: "✗ failing",
    unverifiable: "• unverifiable",
  };
  for (const r of report.results) {
    const mark = marks[r.state] ?? r.state;
    print(`  ${r.id.padEnd(16)}  ${r.probeInput.slice(0, 30).padEnd(32)}  ${mark}`);
    if (r.state !== CapabilityState.PASSING && r.what) {
      print(`      what: ${r.what}`);
      print(`      why:  ${r.why}`);
      print(`      fix:  ${r.fix}`);
    }
  }

  const generatedAt = new Date().toISOString().replace(/\.\d+Z$/, "Z");
  const out = writeReport(report, { generatedAt });
  const nPass = report.results.filter((r) => r.state === CapabilityState.PASSING).length;
  print(`\n  probes: ${nPass}/${report.results.length} capabilities passing`);
  print(`  report: ${out}`);
  return report.passed ? 0 : 1;
}

/**
 * Import the operator's built agent and return its capability-spec registry.
 *
 * `target` is `"auto"` (import ./main.js / ./gjallar_deploy.js / ./agent.js
 * and read the `agent` export) or an explicit `"file#export"` reference
 * (export name defaults to `agent`; a default export is accepted too).
 */
export async function resolveSpecs(
  target: string | null,
): Promise<Record<string, ProbeableSpec>> {
  type AgentLike = { capabilitySpecs?: Record<string, ProbeableSpec> } | undefined;

  if (target === null || target === "auto") {
    for (const candidate of ["main.js", "gjallar_deploy.js", "agent.js"]) {
      let mod: Record<string, unknown>;
      try {
        mod = (await import(pathToFileURL(resolve(candidate)).href)) as Record<string, unknown>;
      } catch {
        continue;
      }
      const obj = (mod["agent"] ?? mod["default"]) as AgentLike;
      if (obj && obj.capabilitySpecs) return obj.capabilitySpecs;
    }
    return {};
  }

  const hash = target.indexOf("#");
  const file = hash === -1 ? target : target.slice(0, hash);
  const exportName = (hash === -1 ? "" : target.slice(hash + 1)) || "agent";
  const mod = (await import(pathToFileURL(resolve(file)).href)) as Record<string, unknown>;
  const obj = (mod[exportName] ?? (exportName === "agent" ? mod["default"] : undefined)) as AgentLike;
  if (obj === undefined || obj === null) {
    throw new Error(`module ${pyRepr(file)} has no export ${pyRepr(exportName)}`);
  }
  return obj.capabilitySpecs ?? {};
}
