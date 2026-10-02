/**
 * `gjallar verify`'s A2A discovery card check (0.31.0). Port of the Python
 * SDK's `_verify_a2a_card.py`.
 *
 * Fetches `/.well-known/agent-card.json` and runs it through
 * `a2aCardProblems`. A card that is there, is JSON and carries every field A2A
 * 1.0 requires is a PASS. Anything else is a WARN, never a FAIL: `gjallar
 * publish` submits this card when it passes and falls back to gjallar.json
 * when it does not, so its absence costs the agent standard A2A clients, not
 * its place on the network.
 *
 * The name must never contain `agent card loads`: `cmdVerify` finds a failed
 * gjallar.json fetch by that substring.
 */

import { A2A_CARD_PATH, a2aCardProblems } from "../a2aCard.js";
import { excLabel, stripTrailingSlashes } from "../cli-shared.js";

export const N_A2A_CARD = "A2A discovery card";

export const A2A_CARD_MISSING_HINT =
  "not served (404): standard A2A clients cannot discover this agent";

/** One GET — the seam tests replace. `timeoutMs` is the whole call's budget. */
export type CardGet = (
  url: string,
  timeoutMs: number,
) => Promise<{ status: number; text(): Promise<string> }>;

// `fetch` is looked up at call time, so a stubbed global is the one used. A
// redirect is answered as the 3xx it is: httpx does not follow one either, and
// neither does the registry's own card fetch, so a card behind a redirect is
// one it cannot read — and the two CLIs must pick the same card.
const fetchGet: CardGet = (url, timeoutMs) =>
  fetch(url, { redirect: "manual", signal: AbortSignal.timeout(timeoutMs) });

export interface A2ACardVerdictOptions {
  /** The caller's card budget, so both cards get the same one. */
  timeoutMs: number;
  httpGet?: CardGet;
}

/** Fetch the A2A card and map what came back to a `[status, detail]`. */
export async function a2aCardVerdict(
  base: string,
  { timeoutMs, httpGet = fetchGet }: A2ACardVerdictOptions,
): Promise<[status: string, detail: string]> {
  let status: number;
  let text: string;
  try {
    // The body is read inside the try: httpx reads the whole body before
    // `get` returns, so a body that breaks off is no response at all there.
    const response = await httpGet(`${stripTrailingSlashes(base)}${A2A_CARD_PATH}`, timeoutMs);
    status = response.status;
    text = await response.text();
  } catch (exc) {
    return ["WARN", excLabel(exc)];
  }
  if (status === 404) return ["WARN", A2A_CARD_MISSING_HINT];
  if (status !== 200) return ["WARN", `status ${status}`];
  let card: unknown;
  try {
    card = JSON.parse(text);
  } catch (exc) {
    // The parser's message alone, as Python prints it; the words are V8's.
    return ["WARN", `invalid JSON: ${exc instanceof Error ? exc.message : String(exc)}`];
  }
  const problems = a2aCardProblems(card);
  if (problems.length === 0) return ["PASS", ""];
  const more = problems.length - 1;
  return ["WARN", problems[0] + (more ? ` (and ${more} more)` : "")];
}
