/**
 * Framework keys `gjallar init` no longer accepts, each with its reason.
 *
 * Port of the Python SDK's `_retired_frameworks.py`. An operator arriving from
 * old docs or a Python command gets an explanation and the way forward instead
 * of the flat "unknown framework" line. `resolveFramework` checks this table
 * before the Python-only redirect.
 *
 * `openai-assistants` was a Python-only key. OpenAI shut the Assistants API
 * down on 2026-08-26, so both SDKs retire it with the same facts, each with
 * its own ecosystem's recipe. Python also answers `http` (removed in 0.9.0,
 * before this port existed, never a Node key): see DESIGN.md, "Accepted
 * deviations".
 */

import { MAX_SOURCE_FILES } from "./project-detection.js";
import type { AssistantsApiScan } from "./project-detection.js";

export const ASSISTANTS_API_SHUTDOWN = "2026-08-26";
export const ASSISTANTS_MIGRATION_URL =
  "https://developers.openai.com/api/docs/assistants/migration";

/** Dead call sites listed before the rest are summarised as "... and N more". */
const MAX_LISTED_SITES = 10;

function assistantsWaysForward(command: string): string[] {
  return [
    "     Ways forward:",
    "",
    "     1. Rebuild the assistant as a Prompt in the OpenAI dashboard",
    "        (OpenAI's own migration path; old asst_ IDs cannot be reused),",
    "        then wrap it with the OpenAI Agents SDK (@openai/agents):",
    '          import { Agent } from "@openai/agents";',
    '          export const supportAgent = new Agent({ name: "support", prompt: { promptId: "pmpt_..." } });',
    `          ${command} --framework openai-agents`,
    "",
    "     2. Let the generated file be the whole agent, with no agent of",
    "        your own:",
    `          ${command} --framework openai`,
    "",
    "     3. Anything else:",
    `          ${command} --framework custom`,
    "",
    `     OpenAI's migration guide: ${ASSISTANTS_MIGRATION_URL}`,
  ];
}

function openaiAssistantsError(command: string): string[] {
  return [
    "  error: --framework openai-assistants was removed. OpenAI shut the",
    `  Assistants API down on ${ASSISTANTS_API_SHUTDOWN}, and every call the template`,
    "  made now returns 404, so an agent built on it can neither register",
    "  nor finish a task.",
    "",
    ...assistantsWaysForward(command),
  ];
}

const RETIRED: ReadonlyMap<string, (command: string) => string[]> = new Map([
  ["openai-assistants", openaiAssistantsError],
]);

export const RETIRED_FRAMEWORKS: ReadonlySet<string> = new Set(RETIRED.keys());

/** The explanation for a retired `--framework` key, one printed line per item. */
export function retiredFrameworkError(key: string, command = "gjallar init"): string[] {
  const render = RETIRED.get(key);
  if (render === undefined) throw new Error(`not a retired framework: ${key}`);
  return render(command);
}

function siteLines(scan: AssistantsApiScan): string[] {
  const lines = scan.sites
    .slice(0, MAX_LISTED_SITES)
    .map(([path, line]) => `       ${path}:${line}`);
  const hidden = scan.sites.length - MAX_LISTED_SITES;
  if (hidden > 0) lines.push(`       ... and ${hidden} more`);
  if (scan.truncated) {
    lines.push(`       (stopped after ${MAX_SOURCE_FILES} files; there may be more)`);
  }
  return lines;
}

/** Why `init` refuses a project whose only agent calls the Assistants API. */
export function assistantsApiError(scan: AssistantsApiScan, command = "gjallar init"): string[] {
  return [
    "  error: this project calls OpenAI's Assistants API, which OpenAI shut",
    `  down on ${ASSISTANTS_API_SHUTDOWN}. Those calls now return 404, so the agent`,
    "  is already down, and there is no gjallar template left to wrap it:",
    "",
    ...siteLines(scan),
    "     If these are not real calls (a comment or docstring, say), pass",
    "     --framework <key> to choose a template yourself.",
    "",
    ...assistantsWaysForward(command),
  ];
}

/** Printed beside a live framework: these leftover lines will fail. */
export function assistantsApiWarning(scan: AssistantsApiScan): string[] {
  return [
    `  warning: OpenAI shut the Assistants API down on ${ASSISTANTS_API_SHUTDOWN};`,
    "  these lines still call it and now return 404:",
    ...siteLines(scan),
  ];
}
