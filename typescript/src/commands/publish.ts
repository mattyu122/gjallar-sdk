/**
 * `gjallar publish` — register the agent on the Gjallar network via
 * `POST /api/v1/registry/apply`, which REQUIRES AUTHENTICATION: the server
 * fetches a card from a URL you name and calls the agent it names, so an
 * application has to be attributable to an account. Credentials come from
 * `gjallar login` (the device-code flow in `auth.ts`), NOT from an environment
 * variable — that flow already persists a refresh token and renews it
 * transparently, so a developer never pastes or re-pastes a bearer string. The
 * registration is filed under that account's verified email, not the `--email`
 * you pass (which the server treats as advisory).
 *
 * What publish does NOT do, as of 0.20.0: gate on locally-run probes. It used
 * to run the operator's own probes and refuse to register if any failed. That
 * gate never bought anyone anything — the operator wrote both the question and
 * the answer key, and the result never left their machine. What it DID do was
 * block honest publishes. Publish now submits what the agent declares; the
 * capabilities on the card are the operator's claim, presented as their claim,
 * and people decide. An agent that misbehaves is demoted off the network
 * afterwards.
 *
 * Port of the Python SDK's `_publish_cmd.py`.
 */

import { apiBase } from "../auth.js";
import { excLabel, isLocalhost, postJson, print, stripTrailingSlashes } from "../cli-shared.js";
import { loadToken, refreshIfNeeded } from "../auth.js";
import { UNSIGNED_ACCEPTED_HINT, probeUnsignedSend } from "./verify.js";

// ===========================================================================
// gjallar publish
// ===========================================================================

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

/** The `defineAgent({...})` snippet the no-capabilities warning prints. Kept
 * on its own so a test can pin its keys to the real `DefineAgentOptions` —
 * `defineAgent` takes `actions`, and a `capabilities` key is silently dropped. */
export const NO_CAPABILITIES_HINT_SNIPPET = 'defineAgent({ ..., actions: ["reservations", "menu"] })';

export const NO_CAPABILITIES_WARNING = `  warning: your card declares no capabilities.

  Capabilities are how people find you. The network matches a person's
  plain-language question against what each agent SAYS it does, so an agent
  that says nothing is an agent nobody is routed to.

  This is a warning, not a refusal — publishing continues. To fix it, add
  capabilities to your agent and redeploy:

      ${NO_CAPABILITIES_HINT_SNIPPET}`;

export const UNSIGNED_ACCEPTED_WARNING = `  warning: ${UNSIGNED_ACCEPTED_HINT}.

  Your agent answered a message/send that carried no invocation proof. On
  the network that means anyone who finds the URL can call it, not just
  Gjallar. The gate flips to strict when the deployed process has
  GJALLAR_PUBLIC_URL set to its own https URL.

  This is a warning, not a refusal — publishing continues.`;

/**
 * Message for "the registry did not answer at all".
 *
 * Names the RESOLVED base URL, which is the whole point: this command used to
 * carry its own `apiBase()` that read only `GJALLAR_API_BASE`, so an operator
 * logged into production published into localhost and got a bare failure
 * naming a URL they never chose.
 */
function unreachableHelp(base: string, exc: unknown): string {
  const label = excLabel(exc);
  return (
    `\n  publish failed: could not reach the Gjallar API at ${base}\n` +
    `  (${label})\n\n` +
    "  the URL above is what your environment resolved to:\n" +
    "    GJALLAR_API_BASE   — explicit URL, wins everything\n" +
    "    GJALLAR_ENV=development — use a backend on http://localhost:8000\n" +
    "    neither set        — https://api.gjallarai.com (the default)\n\n" +
    "  if that URL is right, the service may be down — retry shortly.\n" +
    "  if it is not, set GJALLAR_API_BASE (or unset GJALLAR_ENV) and\n" +
    "  re-run `gjallar login` so your token matches the environment you\n" +
    "  are publishing into."
  );
}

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
 * Register the agent at `base` with the Gjallar registry. `httpPost(url,
 * {json, headers})` is injected so this is unit-testable without a network.
 *
 * `declaredCapabilities` is what the agent's card says it can do, read by the
 * caller. An empty array earns a WARNING and publishing proceeds — an agent
 * with no capabilities is undiscoverable, which is the operator's problem to
 * weigh, not ours to veto. `null` means the caller could not read the card at
 * all and has already said so.
 *
 * `unsignedProbeStatus` is the HTTP status the agent gave one UNSIGNED
 * `message/send`, gathered by the caller (see `unsignedProbeStatus()`). `200`
 * earns the same kind of WARNING: the agent will answer callers who proved
 * nothing. Any other value (a rejection, an unreachable agent, or `null` when
 * the caller skipped the probe) says nothing publish needs to repeat.
 */
export async function publish(opts: {
  base: string;
  contactEmail: string;
  businessName: string;
  httpPost: PublishHttpPost;
  declaredCapabilities?: readonly unknown[] | null;
  unsignedProbeStatus?: number | null;
  /** Injected in tests; defaults to the real `gjallar login` credentials. */
  loadAuthHeaders?: () => Promise<Record<string, string> | null>;
}): Promise<number> {
  const base = stripTrailingSlashes(opts.base);
  const declared = opts.declaredCapabilities ?? null;
  if (declared !== null && declared.length === 0) {
    print(`\n${NO_CAPABILITIES_WARNING}\n`);
  }
  if (opts.unsignedProbeStatus === 200) {
    print(`\n${UNSIGNED_ACCEPTED_WARNING}\n`);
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
  const resolvedBase = apiBase();
  let resp: PublishHttpResponse;
  try {
    resp = await opts.httpPost(`${resolvedBase}/api/v1/registry/apply`, {
      json: payload,
      headers,
    });
  } catch (exc) {
    print(unreachableHelp(resolvedBase, exc));
    return 1;
  }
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
  const n = declared?.length ?? 0;
  print(`\n  published — registration ${registrationId} (${data["status"]}).`);
  if (n > 0) {
    print(`  submitted ${n} declared capabilit${n === 1 ? "y" : "ies"}.`);
  }
  print(
    "  the network lists what your agent says it does, in your words, as\n" +
      "  your claim. It does not verify or rate those claims — people read\n" +
      "  them and decide. An agent that misbehaves is removed.",
  );
  return 0;
}

/**
 * Read the capability list off the agent's own card.
 *
 * Returns `[capabilities, reason]` — `[null, reason]` when the card could not
 * be read. Deliberately reads the CARD rather than importing the operator's
 * module: the card is the artifact the registry will actually fetch, and
 * reading it works identically for an agent written in any language.
 */
export async function readDeclaredCapabilities(
  base: string,
): Promise<[unknown[] | null, string]> {
  let resp: Response;
  try {
    resp = await fetch(`${base}/.well-known/gjallar.json`, {
      signal: AbortSignal.timeout(10_000),
    });
  } catch (exc) {
    return [null, excLabel(exc)];
  }
  if (resp.status !== 200) {
    return [null, `HTTP ${resp.status}`];
  }
  let card: unknown;
  try {
    card = await resp.json();
  } catch (exc) {
    return [null, `invalid JSON: ${excLabel(exc)}`];
  }
  if (typeof card !== "object" || card === null || Array.isArray(card)) {
    return [null, "card is not a JSON object"];
  }
  const caps = (card as Record<string, unknown>)["capabilities"];
  if (caps === undefined || caps === null) {
    return [[], ""];
  }
  if (!Array.isArray(caps)) {
    return [null, "card 'capabilities' is not a list"];
  }
  return [caps, ""];
}

/**
 * Ask a deployed agent whether it accepts an unsigned call.
 *
 * Skipped for localhost: the registry cannot fetch such a URL anyway, and a
 * local `gjallar dev` run is expected to be in warn mode.
 */
export async function unsignedProbeStatus(base: string): Promise<number | null> {
  if (isLocalhost(base)) {
    return null;
  }
  return probeUnsignedSend(base);
}

export interface PublishArgs {
  url: string;
  email: string;
  business?: string | null;
}

/** CLI entry: read what the agent declares, then register it. */
export async function cmdPublish(args: PublishArgs): Promise<number> {
  const base = stripTrailingSlashes(args.url);
  const [capabilities, reason] = await readDeclaredCapabilities(base);
  if (capabilities === null) {
    print(
      `\n  warning: could not read your card to check what it declares (${reason}).\n\n` +
        "  Publishing continues — the registry fetches the card itself and will\n" +
        "  tell you if it cannot reach it.\n",
    );
  }

  const httpPost: PublishHttpPost = async (url, { json, headers }) => {
    const r = await postJson(url, json, 30_000, headers);
    return { statusCode: r.status, json: () => r.json() };
  };

  return publish({
    base,
    contactEmail: args.email,
    businessName: args.business || args.url,
    declaredCapabilities: capabilities,
    unsignedProbeStatus: await unsignedProbeStatus(base),
    httpPost,
  });
}
