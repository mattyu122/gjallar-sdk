/**
 * Which of an agent's two cards `gjallar publish` submits (0.32.0).
 *
 * An SDK agent from 0.31.0 serves two cards for one identity: the standard A2A
 * 1.0 card at `/.well-known/agent-card.json` and the Gjallar-only
 * `/.well-known/gjallar.json`. The registry reads either and makes one record
 * of both (gjallar-api since 2026-10-02), so publish submits the standard card
 * whenever the agent serves a complete one.
 *
 * It falls back to gjallar.json because the CLI and the deployed agent are
 * upgraded separately. A new CLI pointed at an agent still running 0.30 would
 * otherwise submit a card that agent does not serve, and registration would
 * fail on a 404 the operator never caused. An A2A card that is served but
 * incomplete also falls back, when gjallar.json is there.
 *
 * When neither card can be read, the standard path is submitted anyway and the
 * registry's own fetch reports what is wrong with it.
 *
 * `gjallar verify` names the same URL in its "ready to publish" footer through
 * `cardUrl`, so the two commands never point at different cards. Port of the
 * Python SDK's `_card_choice.py`.
 */

import { A2A_CARD_PATH, a2aCardProblems } from "../a2aCard.js";
import { excLabel, stripTrailingSlashes } from "../cli-shared.js";
import type { CardGet } from "./verify-a2a-card.js";

export const GJALLAR_CARD_PATH = "/.well-known/gjallar.json";
const CARD_TIMEOUT_MS = 10_000;

/**
 * The card publish submits, and what it declares. `capabilities` is null when
 * the card could not be read, or its list is not a list; `reason` then says
 * why. A readable card that declares nothing has `capabilities: []`.
 */
export interface ChosenCard {
  url: string;
  card: Record<string, unknown> | null;
  capabilities: unknown[] | null;
  reason: string;
}

// `fetch` is looked up at call time, so a stubbed global is the one used. A
// redirect is answered as the 3xx it is: httpx does not follow one either, and
// neither does the registry's own card fetch, so a card behind a redirect is
// one it cannot read — and the two CLIs must pick the same card.
const fetchGet: CardGet = (url, timeoutMs) =>
  fetch(url, { redirect: "manual", signal: AbortSignal.timeout(timeoutMs) });

/** The card URL to register `base` with: the standard card when the agent
 * serves it complete, gjallar.json otherwise. */
export function cardUrl(base: string, a2aCardComplete: boolean): string {
  return `${stripTrailingSlashes(base)}${a2aCardComplete ? A2A_CARD_PATH : GJALLAR_CARD_PATH}`;
}

/** Both card URLs of one agent. A registration made with either is a
 * registration of this agent. */
export function cardUrls(base: string): [a2a: string, gjallar: string] {
  return [cardUrl(base, true), cardUrl(base, false)];
}

/** Read the agent's cards and pick the one to submit. */
export async function chooseCard(
  base: string,
  { httpGet = fetchGet }: { httpGet?: CardGet } = {},
): Promise<ChosenCard> {
  const [a2aUrl, legacyUrl] = cardUrls(base);
  const [a2a, a2aReason] = await fetchObject(httpGet, a2aUrl);
  if (a2a !== null && a2aCardProblems(a2a).length === 0) {
    return chosen(a2aUrl, a2a, "skills");
  }
  const [legacy, legacyReason] = await fetchObject(httpGet, legacyUrl);
  if (legacy !== null) return chosen(legacyUrl, legacy, "capabilities");
  // Served but incomplete, with nothing to fall back to: the registry names
  // what is missing better than a guess made here.
  if (a2a !== null) return chosen(a2aUrl, a2a, "skills");
  return {
    url: a2aUrl,
    card: null,
    capabilities: null,
    reason: `${A2A_CARD_PATH}: ${a2aReason}; ${GJALLAR_CARD_PATH}: ${legacyReason}`,
  };
}

/** `[card, ""]` for a 200 carrying a JSON object, else `[null, reason]`. */
async function fetchObject(
  httpGet: CardGet,
  url: string,
): Promise<[Record<string, unknown> | null, string]> {
  let status: number;
  let text: string;
  try {
    const response = await httpGet(url, CARD_TIMEOUT_MS);
    status = response.status;
    text = await response.text();
  } catch (exc) {
    return [null, excLabel(exc)];
  }
  if (status !== 200) return [null, `HTTP ${status}`];
  let card: unknown;
  try {
    card = JSON.parse(text);
  } catch (exc) {
    return [null, `invalid JSON: ${exc instanceof Error ? exc.message : String(exc)}`];
  }
  if (typeof card !== "object" || card === null || Array.isArray(card)) {
    return [null, "card is not a JSON object"];
  }
  return [card as Record<string, unknown>, ""];
}

/**
 * A readable card and the list it declares its capabilities in. The A2A card
 * lists them as `skills`; gjallar.json as `capabilities`, which in an A2A card
 * is an object of protocol flags, not a list.
 */
function chosen(url: string, card: Record<string, unknown>, member: string): ChosenCard {
  const declared = card[member];
  if (declared === undefined || declared === null) {
    return { url, card, capabilities: [], reason: "" };
  }
  if (!Array.isArray(declared)) {
    return { url, card, capabilities: null, reason: `card '${member}' is not a list` };
  }
  return { url, card, capabilities: declared, reason: "" };
}
