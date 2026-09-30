/**
 * The handler a scaffold's entry file defines, run for real.
 *
 * `renderAdapter` writes the handler as source for the operator's project, so
 * a test of what it does, rather than of what it says, has to run it. This
 * cuts it out of the rendered file, from its signature to its closing brace,
 * and imports it from a throwaway .mjs, bound to `myAgent`: the name every
 * template imports the operator's agent as. That works for a template whose
 * handler reaches nothing else at module level (langchain, langgraph,
 * mastra); the others call their framework's imports.
 */

import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { expect, onTestFinished } from "vitest";

import { renderAdapter } from "../src/adapters.js";
import type { FrameworkId } from "../src/adapters.js";
import type { Handler } from "../src/index.js";

const RENDER = {
  name: "Bella Italia",
  description: "Books tables.",
  industry: "restaurant",
  capabilities: [],
  lang: "js" as const,
};

/** The handler `renderAdapter` writes for `framework`, bound to `myAgent`. */
export async function generatedHandler(framework: FrameworkId, myAgent: unknown): Promise<Handler> {
  const source = renderAdapter(framework, RENDER);
  const start = source.search(/^async function handler\(/m);
  expect(start, "no top-level async function handler(").toBeGreaterThanOrEqual(0);
  const handler = source.slice(start, source.indexOf("\n}\n", start) + 2);
  const dir = mkdtempSync(join(tmpdir(), "gjallar-handler-"));
  onTestFinished(() => rmSync(dir, { recursive: true, force: true }));
  const file = join(dir, "handler.mjs");
  writeFileSync(file, `export default (myAgent) => {\n${handler}\nreturn handler;\n};\n`);
  const module = (await import(pathToFileURL(file).href)) as { default: (a: unknown) => Handler };
  return module.default(myAgent);
}
