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
import {
  excLabel,
  isDict,
  isLocalhost,
  postJson,
  print,
  pyStr,
  pyTruthy,
  stripTrailingSlashes,
} from "../cli-shared.js";
import { loadToken, refreshIfNeeded } from "../auth.js";
import { pyStrip } from "../evaluation.js";
import { cardUrls, chooseCard } from "./card-choice.js";
import { UNSIGNED_ACCEPTED_HINT, probeUnsignedSend } from "./verify.js";

// ===========================================================================
// gjallar publish
// ===========================================================================

/** Injected registry-POST response — the Python duck type (`status_code`,
 * `.json()`), spelled camelCase for the TS public API. `json()` may return a
 * promise; a body that does not decode may throw or reject, and publish reads
 * either as an answer that confirms nothing. */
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

// The two unique indexes migration 00067 put on agent_registrations, by name.
// A refusal is matched on these rather than on the SQLSTATE, because 23505 is
// every unique constraint on the table and says nothing about which one fired.
const DUPLICATE_INDEXES = [
  "uniq_agent_registrations_live",
  "uniq_agent_registrations_one_per_identity",
];

// Used only when the registry said nothing usable — an older deployment that
// answers 200-with-an-error rather than 409. Deliberately does NOT claim the
// existing listing is live: `uniq_agent_registrations_live` also indexes
// `pending_review` and `needs_fixes`, so a stalled submission holds the slot
// exactly as a live listing does, and telling that operator their agent is
// fine sends them away from the one thing that would fix it.
const DUPLICATE_REFUSED = `  publish refused: the registry already holds a listing slot for this agent.

  One listing per (contact email, card URL) is allowed and the second was
  refused, so nothing was filed by this command.

  A slot is held by a STALLED submission just as much as by a live listing,
  so this on its own does not tell you your agent is on the network. Check
  which it is before deciding what to do — GET /api/v1/registry/by-email
  lists your submissions and their status.`;

const notFiled = (error: string): string => `  publish failed: the registry answered, but reported an error instead of
  filing the registration:

    ${error}

  Nothing was registered. Any id in that answer names a row that does not
  exist, so do not record it — fix the cause above and publish again.`;

const unreadableResponse = (status: number): string => `  publish failed: the registry answered HTTP ${status} with a body this
  client could not read as JSON.

  Nothing in that answer confirms a registration, so treat it as not made.
  Re-run publish; if it keeps happening, report the status above.`;

/**
 * The decoded JSON body, or null when it does not decode.
 *
 * `resp.json()` used to be awaited unguarded, so a body that does not decode
 * left publish as the parser's SyntaxError — a stack trace where the operator
 * needed a sentence. It is read once here because the body is also what
 * decides whether the publish happened at all. A JSON `null` reads the same
 * as no body: neither confirms a registration.
 */
async function responseBody(resp: PublishHttpResponse): Promise<unknown> {
  try {
    return await resp.json();
  } catch {
    return null;
  }
}

/**
 * The registry's own words for a refusal, or "" when it reported none.
 *
 * Three shapes, because one SDK meets more than one registry version.
 * Measured 2026-09-19 against api.gjallarai.com: `error` was an object of
 * `message` / `code` / `details` carrying the Postgres refusal. The service's
 * own fallback branch stringifies its exception instead, so `error` can be a
 * plain string. A FastAPI refusal carries `detail`.
 *
 * Only a value Python would call true counts as a report: a body that carries
 * the key with nothing in it has said nothing, and reading presence alone
 * would turn every successful publish into a failure.
 */
function registryError(body: unknown): string {
  if (!isDict(body)) return "";
  const reported = pyTruthy(body["error"]) ? body["error"] : body["detail"];
  if (typeof reported === "string") return pyStrip(reported);
  if (isDict(reported)) {
    return ["message", "details"]
      .filter((key) => pyTruthy(reported[key]))
      .map((key) => pyStr(reported[key]))
      .join(" — ");
  }
  return pyTruthy(reported) ? pyStr(reported) : "";
}

/**
 * Why the registry did not file this registration, or null if it did.
 *
 * A 200 is not a filing. Measured 2026-09-19 against api.gjallarai.com: POST
 * /registry/apply answered HTTP 200 carrying a complete-looking row AND an
 * `error` naming Postgres 23505 on uniq_agent_registrations_live. Nothing was
 * written, and publish printed "published" for an id that a following read of
 * /registry/by-email could not find.
 *
 * Both shapes are handled on purpose: the registry now answers 409, but an
 * SDK does not get to pick which deployment it talks to.
 */
function refusalMessage(statusCode: number, body: unknown): string | null {
  const error = registryError(body);
  if (statusCode === 409 || DUPLICATE_INDEXES.some((index) => error.includes(index))) {
    // The registry reads the row that actually blocked this and names its
    // state. Its words beat a guess made here.
    return error ? `  publish refused — nothing was filed.\n\n    ${error}` : DUPLICATE_REFUSED;
  }
  if (error) return notFiled(error);
  return isDict(body) ? null : unreadableResponse(statusCode);
}

/** What the not-live messages name. */
interface NotLive {
  rid: string;
  status: string;
  registryBase: string;
}

// A submission is filed and activated in the SAME request, so the reply
// already says which happened: `status` is 'active' and `agent_id` is a real
// id, or it is not. publish() used to print "published — registration <id>
// (pending_review)." and return 0 for both. Nothing downstream re-checks a
// stalled row, so this output is the only chance to notice.
const notLiveStuck = ({ rid, status, registryBase }: NotLive): string =>
  `  submitted, but NOT live — registration ${rid} (status ${status}).

  The registry files a submission and activates it in the same request. This
  one was filed and the activation did not finish, so your agent is not on
  the network. Nothing watches that state afterwards: no queue, no retry and
  no alert, so this message is the only signal you get.

  Publishing again will not clear it — the filed row holds your one listing
  slot for this card URL and the registry refuses the second. Retire it
  first, then publish again:

      POST ${registryBase}/api/v1/registry/withdraw/${rid}`;

const notLiveChecks = ({ rid, status, registryBase }: NotLive, failed: string): string =>
  `  submitted, but NOT live — registration ${rid} (status ${status}).

  Your agent did not pass the registry's automated checks, so it was filed
  without being activated and is not on the network.
${failed}
  Fix the agent, then retire this submission and publish again — the filed
  row holds your one listing slot, so publishing over it is refused:

      POST ${registryBase}/api/v1/registry/withdraw/${rid}`;

/**
 * The checks the registry says failed, one per line, or "".
 *
 * `verification_checks` is stored on the row and therefore comes back on the
 * reply. Without it the operator is told only that "checks failed" and has
 * to go read the row to learn which.
 */
function failedChecks(data: Record<string, unknown>): string {
  const checks = data["verification_checks"];
  if (!Array.isArray(checks)) return "";
  const lines = checks
    .filter((c): c is Record<string, unknown> => isDict(c) && !pyTruthy(c["passed"]))
    .map((c) => `    - ${pyStr(c["check"])}: ${pyTruthy(c["detail"]) ? pyStr(c["detail"]) : "failed"}`);
  return lines.length > 0 ? `\n  what failed:\n${lines.join("\n")}\n` : "";
}

/** Why this submission is not on the network, and what clears it. */
function notLiveMessage(data: Record<string, unknown>, notLive: NotLive): string {
  const shown = { ...notLive, status: notLive.status || "unknown" };
  return notLive.status === "needs_fixes"
    ? notLiveChecks(shown, failedChecks(data))
    : notLiveStuck(shown);
}

/** A registration status as the registry's rules compare it. */
function statusOf(value: unknown): string {
  return typeof value === "string" ? pyStrip(value).toLowerCase() : "";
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
  // 409 joins the success codes here only so its body is read for the words
  // the registry used; refusalMessage never lets one through as a publish.
  if (![200, 201, 409].includes(resp.statusCode)) {
    print(`  publish failed: HTTP ${resp.statusCode}`);
    return 1;
  }
  const body = await responseBody(resp);
  const refusal = refusalMessage(resp.statusCode, body);
  if (refusal !== null) {
    print(`\n${refusal}\n`);
    return 1;
  }
  const data = isDict(body) ? body : {};
  // The registry returns the row under "id"; "registration_id" was never a
  // field on the response, so this printed "registration None" every time.
  // Python's `id or registration_id or "?"`.
  const registrationId = pyStr([data["id"], data["registration_id"]].find(pyTruthy) ?? "?");
  const status = statusOf(data["status"]);

  // 'active' is the only status that means the agent is on the network, and
  // the reply carries agent_id=null whenever it is not. Exit non-zero so a
  // script or CI step cannot read a stalled submission as a deployment.
  if (status !== "active" || (data["agent_id"] ?? null) === null) {
    print(`\n${notLiveMessage(data, { rid: registrationId, status, registryBase: resolvedBase })}\n`);
    return 1;
  }

  const n = declared?.length ?? 0;
  print(`\n  published — registration ${registrationId} is LIVE on the network.`);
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
 * Whether the slot-holder is actually on the network, and what to do.
 *
 * The notice used to print the status with no verdict, so an operator whose
 * submission had stalled read "already holds a listing slot" as "already
 * listed, nothing to do". Nothing re-checks a stalled row: pending_review and
 * needs_fixes hold the slot until withdrawn, and the withdraw route is the
 * only thing that clears it.
 */
function alreadyRegisteredVerdict(status: string, rid: string): string {
  const withdraw = `POST /api/v1/registry/withdraw/${rid}`;
  switch (statusOf(status)) {
    case "active":
      return (
        "  It is LIVE on the network. If you are re-publishing after a\n" +
        "  change, you do not need to: the existing listing is re-checked\n" +
        "  on its own."
      );
    case "pending_review":
      return (
        "  It is NOT live. The submission was filed but its activation did\n" +
        "  not finish, and nothing retries that state. Retire it with\n" +
        `  ${withdraw}, then publish again.`
      );
    case "needs_fixes":
      return (
        "  It is NOT live. The submission did not pass the automated\n" +
        "  checks. Fix the agent, retire this one with\n" +
        `  ${withdraw}, then publish again.`
      );
    default:
      return (
        "  Whether it is live depends on the status above — only 'active'\n" +
        "  means the agent is on the network."
      );
  }
}

/** Why publish stops for an agent that already holds a listing slot. */
function alreadyRegistered(row: RegistrationRow): string {
  const rid = row.id || "unknown";
  return `  This agent already holds a listing slot.

    listing   ${row.business_name || "(unnamed)"}
    status    ${row.status || "unknown"}
    submitted ${(row.created_at || "unknown").slice(0, 10)}
    id        ${rid}

${alreadyRegisteredVerdict(row.status || "", rid)}

  Publishing again does not create a second listing: the registry allows one
  per (contact email, card URL) and refuses the second, so the application is
  rejected rather than filed.

  That rule keys on the exact URL. This check is wider: it matches both of
  your agent's card URLs (gjallar.json and agent-card.json) and the name its
  card declares, because an agent redeployed to a NEW url, or moving from one
  card to the other, gets past the URL rule, and the registry's second rule,
  one listing per (contact email, agent identity), only applies once a
  listing is approved and given an identity. To submit anyway, pass
  --republish.`;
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
    print(`\n${alreadyRegistered(already)}\n`);
    return 1;
  }

  // The body is read inside the call, as httpx.post reads it: fetch resolves
  // at the headers, so a connection that dies after them would otherwise read
  // as a registry that answered with a bad body rather than one not reached.
  const httpPost: PublishHttpPost = async (url, { json, headers }) => {
    const r = await postJson(url, json, 30_000, headers);
    const text = await r.text();
    return { statusCode: r.status, json: () => JSON.parse(text) };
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
