/**
 * `gjallar publish` — gate on verified probes, then register the agent-app
 * via the public `POST /api/v1/registry/apply` endpoint (no auth): the server
 * fetches the agent's card from the URL and verifies it server-side. The SDK
 * probes run FIRST so a published agent is one whose actions actually passed
 * — the harness owns that gate, the developer does not self-assert it.
 * Port of the Python SDK's `_publish_cmd.py`.
 */

import { runProbes } from "../probes.js";
import type { ProbePost, ProbeableSpec } from "../probes.js";
import { CapabilityState } from "../capabilities.js";
import { cmdVerify, resolveSpecs } from "./verify.js";
import { postJson, print, stripTrailingSlashes } from "../cli-shared.js";

// ===========================================================================
// gjallar publish
// ===========================================================================

function apiBase(): string {
  return stripTrailingSlashes(process.env["GJALLAR_API_BASE"] ?? "http://localhost:8000");
}

/** Injected registry-POST response — the Python duck type (`status_code`,
 * `.json()`), spelled camelCase for the TS public API. */
export interface PublishHttpResponse {
  statusCode: number;
  json(): unknown;
}

export type PublishHttpPost = (
  url: string,
  opts: { json: Record<string, unknown> },
) => PublishHttpResponse | Promise<PublishHttpResponse>;

/**
 * Probe-gate then register. `probePost` runs a probe against the live agent;
 * `httpPost(url, {json})` posts to the registry. Both are injected so this is
 * unit-testable without a network.
 */
export async function publish(opts: {
  base: string;
  contactEmail: string;
  businessName: string;
  specs: Record<string, ProbeableSpec>;
  probePost: ProbePost;
  httpPost: PublishHttpPost;
}): Promise<number> {
  const base = stripTrailingSlashes(opts.base);
  const report = await runProbes(opts.specs, { post: opts.probePost });
  const failing = report.results.filter((r) => r.state === CapabilityState.FAILING);
  if (failing.length > 0) {
    print(`\n  publish refused — ${failing.length} capability probe(s) FAILING:`);
    for (const r of failing) {
      print(`    ✗ ${r.id}: ${r.why}`);
    }
    print("  fix the agent (or the probe), re-run `gjallar verify --probes`, then publish.");
    return 1;
  }

  const payload = {
    agent_card_url: `${base}/.well-known/gjallar.json`,
    contact_email: opts.contactEmail,
    business_name: opts.businessName,
  };
  const resp = await opts.httpPost(`${apiBase()}/api/v1/registry/apply`, { json: payload });
  if (resp.statusCode !== 200 && resp.statusCode !== 201) {
    print(`  publish failed: HTTP ${resp.statusCode}`);
    return 1;
  }
  const data = (await resp.json()) as Record<string, unknown>;
  // The registry returns the row under "id"; "registration_id" was never a
  // field on the response, so this printed "registration None" every time.
  const registrationId = data["id"] || data["registration_id"] || "?";
  print(`\n  published — registration ${registrationId} (${data["status"]}).`);
  return 0;
}

export interface PublishArgs {
  url: string;
  email: string;
  business?: string | null;
  probesFrom?: string | null;
}

/** CLI entry: resolve specs (like `verify --probes`), probe the live agent,
 * then register. */
export async function cmdPublish(args: PublishArgs): Promise<number> {
  const base = stripTrailingSlashes(args.url);
  const specs = await resolveSpecs(args.probesFrom ?? "auto");
  if (Object.keys(specs).length === 0) {
    print("  no verifiable capabilities declared — nothing to publish as verified.");
    print("  declare Action(id=..., probe=Probe(...)) so publish can prove the agent works.");
    return 1;
  }

  const probePost: ProbePost = async (body) => {
    const r = await postJson(`${base}/a2a`, body, 30_000);
    return (await r.json()) as unknown;
  };

  const httpPost: PublishHttpPost = async (url, { json }) => {
    const r = await postJson(url, json, 30_000);
    return { statusCode: r.status, json: () => r.json() };
  };

  return publish({
    base,
    contactEmail: args.email,
    businessName: args.business || args.url,
    specs,
    probePost,
    httpPost,
  });
}
