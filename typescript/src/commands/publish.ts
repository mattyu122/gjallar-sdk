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
 * Which card it submits, as of 0.32.0: the standard A2A card at
 * `/.well-known/agent-card.json` when the agent serves a complete one, else
 * gjallar.json — `card-choice.ts` has the rule and why it falls back.
 *
 * Port of the Python SDK's `_publish_cmd.py`.
 */

import { apiBase } from "../auth.js";
import { excLabel, isLocalhost, postJson, print, stripTrailingSlashes } from "../cli-shared.js";
import { loadToken, refreshIfNeeded } from "../auth.js";
import { cardUrls, chooseCard } from "./card-choice.js";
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

  Only \`gjallar init\` and \`gjallar spec\` work signed out;
  \`gjallar verify\` will start the device-code flow for you.`;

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

  Your agent answered a message that carried no invocation proof. On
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
 * send, gathered by the caller (see `unsignedProbeStatus()`). `200`
 * earns the same kind of WARNING: the agent will answer callers who proved
 * nothing. Any other value (a rejection, an unreachable agent, or `null` when
 * the caller skipped the probe) says nothing publish needs to repeat.
 */
export async function publish(opts: {
  /** Submitted exactly as given; `cmdPublish` passes the card `chooseCard` picked. */
  cardUrl: string;
  contactEmail: string;
  businessName: string;
  httpPost: PublishHttpPost;
  declaredCapabilities?: readonly unknown[] | null;
  unsignedProbeStatus?: number | null;
  /** Injected in tests; defaults to the real `gjallar login` credentials. */
  loadAuthHeaders?: () => Promise<Record<string, string> | null>;
}): Promise<number> {
  const declared = opts.declaredCapabilities ?? null;
  if (declared !== null && declared.length === 0) {
    print(`\n${NO_CAPABILITIES_WARNING}\n`);
  }
  if (opts.unsignedProbeStatus === 200) {
    print(`\n${UNSIGNED_ACCEPTED_WARNING}\n`);
  }

  const payload = {
    agent_card_url: opts.cardUrl,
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

/** A registration in one of these states does not stand in the way of a new one. */
const SUPERSEDED_STATUSES = new Set(["rejected", "revoked", "withdrawn", "demoted"]);

interface RegistrationRow {
  id?: string;
  business_name?: string;
  status?: string;
  created_at?: string;
  agent_card_url?: string;
}

/**
 * This caller's own live registration for this agent — either of its card
 * URLs, or its name — or null.
 *
 * Never throws and never blocks on its own failure: an unreachable registry
 * means "cannot tell", and refusing to publish because a PRE-CHECK failed
 * would be worse than the duplicate it guards against. A registry that could
 * not answer is said in one line, though: since 0.32.0 the registry's own URL
 * rule no longer catches an agent re-published with its other card. A missing
 * token says nothing, because publish refuses on it anyway.
 */
export async function existingRegistration(
  base: string,
  contactEmail: string,
  agentName = "",
): Promise<RegistrationRow | null> {
  const headers = await authHeaders();
  if (headers === null) return null;
  // Either of the agent's two cards: a listing made with gjallar.json before
  // 0.32.0 is this agent as much as one made with agent-card.json.
  const ownUrls: string[] = cardUrls(base);
  try {
    const url = `${apiBase()}/api/v1/registry/by-email?email=${encodeURIComponent(contactEmail)}`;
    const resp = await fetch(url, { headers, signal: AbortSignal.timeout(15_000) });
    if (resp.status !== 200) return precheckUnavailable(`HTTP ${resp.status}`);
    let rows: unknown;
    try {
      rows = await resp.json();
    } catch {
      return precheckUnavailable("unreadable answer");
    }
    if (!Array.isArray(rows)) return precheckUnavailable("unexpected answer");
    // The URL is not the agent: redeploying moves it (App Runner mints a fresh
    // random hostname each time), so a URL-only rule would list one agent twice
    // at two addresses. The name IS the identity the protocol uses — agent_id
    // is a uuid5 over it. A DIFFERENT agent under the same email is untouched.
    const wanted = agentName.trim().toLowerCase();
    for (const row of rows as RegistrationRow[]) {
      if (!row || typeof row !== "object") continue;
      if (SUPERSEDED_STATUSES.has((row.status || "").trim().toLowerCase())) continue;
      const sameUrl = ownUrls.includes((row.agent_card_url || "").replace(/\/+$/, ""));
      const sameAgent =
        wanted !== "" && (row.business_name || "").trim().toLowerCase() === wanted;
      if (sameUrl || sameAgent) return row;
    }
    return null;
  } catch (exc) {
    return precheckUnavailable(exc instanceof Error ? exc.constructor.name : String(exc));
  }
}

/** Say the duplicate pre-check could not run, and carry on. */
function precheckUnavailable(reason: string): null {
  print(
    `\n  note: could not check whether this agent is already listed (${reason}).\n\n` +
      "  Publishing continues. If it already holds a listing, made with either of\n" +
      "  its card URLs, this submission may be filed without going live — check the\n" +
      "  status it reports below.\n",
  );
  return null;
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
  /** Create a SECOND listing for an agent that is already registered. */
  republish?: boolean;
}

/** CLI entry: read what the agent declares, then register it. */
export async function cmdPublish(args: PublishArgs): Promise<number> {
  const base = stripTrailingSlashes(args.url);
  const chosen = await chooseCard(base);
  const name = chosen.card?.["name"];
  const cardName = typeof name === "string" && name ? name : null;
  if (chosen.capabilities === null) {
    print(
      `\n  warning: could not read your card to check what it declares (${chosen.reason}).\n\n` +
        `  Publishing continues with ${chosen.url} — the registry fetches the card\n` +
        "  itself and will tell you if it cannot reach it. If registration comes back\n" +
        "  needing fixes, start by confirming a card is served at that URL.\n",
    );
  }

  const already = await existingRegistration(base, args.email, cardName ?? "");
  if (already && !args.republish) {
    print(
      "\n  This agent already holds a listing slot.\n\n" +
        `    listing   ${already.business_name || "(unnamed)"}\n` +
        `    status    ${already.status || "unknown"}\n` +
        `    submitted ${(already.created_at || "unknown").slice(0, 10)}\n` +
        `    id        ${already.id || "unknown"}\n\n` +
        "  Publishing again does not create a second listing: the registry allows\n" +
        "  one per (contact email, card URL) and refuses the second. This check is\n" +
        "  wider — it matches both of your agent's card URLs and its name, which\n" +
        "  that rule cannot see. To submit anyway, pass --republish.\n",
    );
    return 1;
  }

  const httpPost: PublishHttpPost = async (url, { json, headers }) => {
    const r = await postJson(url, json, 30_000, headers);
    return { statusCode: r.status, json: () => r.json() };
  };

  return publish({
    cardUrl: chosen.url,
    contactEmail: args.email,
    // The card already names the agent. Defaulting to the URL is how a listing
    // ends up called "https://mzk4ziss6a.us-east-1.awsapprunner.com" in a
    // directory customers read.
    businessName: args.business || cardName || args.url,
    declaredCapabilities: chosen.capabilities,
    unsignedProbeStatus: await unsignedProbeStatus(base),
    httpPost,
  });
}
