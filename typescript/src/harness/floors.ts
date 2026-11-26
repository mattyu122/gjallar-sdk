/**
 * The network floors: limits an agent must admit so Gjallar's calls get
 * through — the port of `gjallar/harness/floors.py`.
 *
 * Gjallar holds an agent to account for every call it refuses, and exempts a
 * 429 or 413 only when its own records show the call was past one of these
 * floors. A limit set below a floor therefore refuses calls that count
 * against the agent. The app factory warns about each one; it never refuses
 * to start, because the limit is the operator's to choose.
 *
 * The lines are pinned by tests/vectors/network_floors.json and are
 * byte-identical in the Python SDK, so they name no language's parameter
 * syntax.
 */

import type { HarnessConfig } from "./config.js";
import { parseRate } from "./config.js";

export const NETWORK_FLOOR_RATE_PER_MIN = 60;
export const NETWORK_FLOOR_MESSAGE_BYTES = 262_144;
export const NETWORK_FLOOR_BODY_BYTES = 1_048_576;

/**
 * The fewest calls a window must admit. Gjallar may send its whole per-minute
 * floor at once, so a window shorter than a minute still has to admit all of
 * it.
 */
function rateFloor(windowSeconds: number): number {
  return Math.floor((NETWORK_FLOOR_RATE_PER_MIN * Math.max(60, windowSeconds)) / 60);
}

function rateProblem(spec: string): string | null {
  const [count, windowSeconds] = parseRate(spec);
  const needed = rateFloor(windowSeconds);
  if (count >= needed) return null;
  // Python str.partition("/")[2].strip(): the unit as the operator wrote it.
  const unit = spec.slice(spec.indexOf("/") + 1).trim();
  return (
    `the rate limit '${spec}' is below the Gjallar network floor of ` +
    `${NETWORK_FLOOR_RATE_PER_MIN} calls in any 60 seconds: calls from Gjallar past it ` +
    `are refused with 429. Use at least '${needed}/${unit}', or turn the limit off.`
  );
}

/**
 * One line per limit in `cfg` below its network floor, body then message then
 * rate; empty when every limit admits what Gjallar may send. A limit that is
 * off (`null`) never falls short.
 */
export function networkFloorProblems(cfg: HarnessConfig): string[] {
  const problems: string[] = [];
  if (cfg.maxBodyBytes != null && cfg.maxBodyBytes < NETWORK_FLOOR_BODY_BYTES) {
    problems.push(
      `the request body limit of ${cfg.maxBodyBytes} bytes is below the Gjallar ` +
        `network floor of ${NETWORK_FLOOR_BODY_BYTES} bytes: larger requests from Gjallar ` +
        `are refused with 413. Use at least ${NETWORK_FLOOR_BODY_BYTES}, or turn the ` +
        "limit off.",
    );
  }
  if (cfg.maxMessageBytes != null && cfg.maxMessageBytes < NETWORK_FLOOR_MESSAGE_BYTES) {
    problems.push(
      `the message size limit of ${cfg.maxMessageBytes} bytes is below the Gjallar ` +
        `network floor of ${NETWORK_FLOOR_MESSAGE_BYTES} bytes: longer messages from ` +
        `Gjallar are refused with 413. Use at least ${NETWORK_FLOOR_MESSAGE_BYTES}, or ` +
        "turn the limit off.",
    );
  }
  if (cfg.rateLimit) {
    const rate = rateProblem(cfg.rateLimit);
    if (rate !== null) problems.push(rate);
  }
  return problems;
}
