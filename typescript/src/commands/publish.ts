/**
 * `gjallar publish` — gate on verified probes, then register the agent-app
 * via `POST /api/v1/registry/apply`, which REQUIRES AUTHENTICATION: the server
 * fetches a card from a URL you name and, where the capability audit is
 * enabled, sends generated invocations to the agent it names, so an
 * application has to be attributable to an account. Credentials come from
 * `gjallar login` (the device-code flow in `auth.ts`), NOT from an environment
 * variable — that flow already persists a refresh token and renews it
 * transparently, so a developer never pastes or re-pastes a bearer string. The
 * registration is filed under that account's verified email, not the `--email`
 * you pass (which the server treats as advisory).
 *
 * The SDK probes run FIRST so a published agent is one whose actions actually
 * passed — the harness owns that gate, the developer does not self-assert it.
 * Port of the Python SDK's `_publish_cmd.py`.
 */

import { runProbes } from "../probes.js";
import type { ProbePost, ProbeableSpec } from "../probes.js";
import { CapabilityState } from "../capabilities.js";
import { cmdVerify, resolveSpecs } from "./verify.js";
import { postJson, print, stripTrailingSlashes } from "../cli-shared.js";
import { loadToken, refreshIfNeeded } from "../auth.js";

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
  opts: { json: Record<string, unknown>; headers: Record<string, string> },
) => PublishHttpResponse | Promise<PublishHttpResponse>;

const NO_TOKEN_HELP = `  publish needs you to be signed in.

  Registering makes the server fetch a URL you chose and call the agent it
  names, so applications must belong to an account:

      gjallar login

  Only \`gjallar init\`, \`dev\` and \`spec\` work signed out; \`wrap\` and
  \`verify\` will start the device-code flow for you.`;

/**
 * Bearer header for the registry, or null when not signed in. Refreshes a
 * near-expiry token in place — a developer who logged in last week should not
 * have publish fail on them.
 */
async function authHeaders(): Promise<Record<string, string> | null> {
  const stored = loadToken();
  if (stored === null) return null;
  try {
    const fresh = await refreshIfNeeded(stored);
    return { Authorization: `Bearer ${fresh.accessToken}` };
  } catch {
    return null;
  }
}

/**
 * Probe-gate then register. `probePost` runs a probe against the live agent;
 * `httpPost(url, {json, headers})` posts to the registry. Both are injected so
 * this is unit-testable without a network.
 */
export async function publish(opts: {
  base: string;
  contactEmail: string;
  businessName: string;
  specs: Record<string, ProbeableSpec>;
  probePost: ProbePost;
  httpPost: PublishHttpPost;
  /** Injected in tests; defaults to the real `gjallar login` credentials. */
  loadAuthHeaders?: () => Promise<Record<string, string> | null>;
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
  const headers = await (opts.loadAuthHeaders ?? authHeaders)();
  if (headers === null) {
    print(NO_TOKEN_HELP);
    return 1;
  }
  const resp = await opts.httpPost(`${apiBase()}/api/v1/registry/apply`, {
    json: payload,
    headers,
  });
  if (resp.statusCode === 401 || resp.statusCode === 403) {
    print(
      `  publish refused: HTTP ${resp.statusCode} — the registry rejected your ` +
        "credentials. Run `gjallar login` and try again.",
    );
    return 1;
  }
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

  const httpPost: PublishHttpPost = async (url, { json, headers }) => {
    const r = await postJson(url, json, 30_000, headers);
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
