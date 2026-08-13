/**
 * `gjallar spec` subcommand — prints the Gjallar protocol spec to stdout.
 *
 * Port of the Python SDK's `_spec_cmd.py`.
 *
 * Discoverable from `gjallar --help`. No internet needed, no link rot.
 * Operators implementing Gjallar in a non-Node language can pipe it to a
 * file, paste it into a chat, or just read it inline.
 *
 * The spec content is bundled inside the npm package at the package root
 * (`GJALLAR-spec.md`, listed in package.json `files`). Single source of
 * truth: the canonical version lives at `docs/protocols/GJALLAR-spec.md`
 * in the gjallar-sdk repo and is copied here on every release — the same
 * arrangement Python uses via its `[tool.hatch.build.force-include]` entry.
 *
 * Resolution is relative to this module rather than to `process.cwd()` so
 * it works from any directory, and it is depth-symmetric between the two
 * layouts this file ever runs in:
 *
 *   <pkg>/src/commands/spec.ts   (tsx / vitest)  → ../../GJALLAR-spec.md
 *   <pkg>/dist/commands/spec.js  (published)     → ../../GJALLAR-spec.md
 *
 * tsconfig pins `rootDir: "src"` / `outDir: "dist"`, so the compiled file
 * keeps the same nesting depth and one lookup covers both. A second,
 * shallower candidate is tried as a belt-and-suspenders fallback in case a
 * downstream bundler flattens the output.
 */

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SPEC_FILENAME = "GJALLAR-spec.md";

/**
 * Where to point an operator when the bundled copy is unreachable.
 * Kept byte-identical to the Python SDK's fallback so both SDKs name the
 * same canonical document — this string is protocol documentation, not
 * ecosystem-specific guidance.
 */
export const CANONICAL_SPEC_URL =
  "https://github.com/mattyu122/agentstore/blob/main/docs/protocols/GJALLAR-spec.md";

const HERE = dirname(fileURLToPath(import.meta.url));

/** Candidate locations for the bundled spec, in resolution order. */
export const SPEC_SEARCH_PATHS: readonly string[] = [
  // src/commands/ and dist/commands/ are both two levels below the package
  // root, where `files: ["GJALLAR-spec.md", ...]` places the markdown.
  resolve(HERE, "..", "..", SPEC_FILENAME),
  // Defensive: a flattened build (bundler emitting dist/cli.js only) puts
  // this module one level below the package root instead.
  resolve(HERE, "..", SPEC_FILENAME),
];

const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

/**
 * Read the bundled spec markdown, or `null` when no candidate is readable.
 *
 * Never throws: a missing file, a directory in the way, or a permission
 * error all fall through to the next candidate and ultimately to `null`.
 * Mirrors Python's `try: resources.files(...).read_text() except ...`.
 */
export function readBundledSpec(
  searchPaths: readonly string[] = SPEC_SEARCH_PATHS,
): string | null {
  for (const candidate of searchPaths) {
    try {
      return readFileSync(candidate, "utf8");
    } catch {
      // ENOENT / EISDIR / EACCES — try the next layout.
      continue;
    }
  }
  return null;
}

/** `gjallar spec` takes no options; the type exists for dispatch symmetry. */
export type SpecArgs = Record<string, never>;

/** Injection seam so the missing-spec branch is unit-testable without
 * moving files around on disk (same style as `publish()`'s injected posts). */
export interface SpecDeps {
  readSpec?: () => string | null;
}

/**
 * Print the Gjallar protocol spec to stdout.
 *
 * Falls back to a one-line URL pointer if the bundled resource is missing —
 * defensive against weird install conditions (pruned `files`, a bundler that
 * dropped the asset, a partial `npm install`). The fallback never crashes the
 * CLI; operators get something actionable either way.
 */
export async function cmdSpec(_args: SpecArgs = {}, deps: SpecDeps = {}): Promise<number> {
  const specText = (deps.readSpec ?? readBundledSpec)();
  if (specText === null) {
    print(
      "  error: bundled Gjallar spec not found in this install.\n" +
        "  see the canonical spec at:\n" +
        `  ${CANONICAL_SPEC_URL}`,
    );
    return 1;
  }
  print(specText);
  return 0;
}
