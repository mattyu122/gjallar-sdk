/**
 * `gjallar init --dry-run` reports what it would write and creates nothing,
 * not even the target directory. Mirrors `../tests/test_init_dry_run.py`:
 * pip created that directory before its dry-run check, so a dry run of
 * `--force-new` or of a new `--dir` left it behind, empty. The case pip's file
 * adds for a real run that stops at the framework prompt is init.test.ts's
 * "exits 130 with scripting guidance when there is no TTY".
 *
 * Hermetic: every case runs inside a fresh `os.tmpdir()` directory passed via
 * `cwd`, and prompts are injected — the real HOME, cwd, and stdin are never
 * touched.
 */

import { mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { cmdInit } from "../src/commands/init.js";
import type { InitArgs, PromptFn } from "../src/commands/init.js";

// --- fixtures ----------------------------------------------------------------

let tmp: string;
let stdoutLines: string[];

beforeEach(() => {
  tmp = mkdtempSync(join(tmpdir(), "gjallar-init-dry-run-"));
  stdoutLines = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    stdoutLines.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  rmSync(tmp, { recursive: true, force: true });
});

const stdout = (): string => stdoutLines.join("");

/** A prompt that must never fire — any call fails the test loudly. */
const noPrompt: PromptFn = async (message) => {
  throw new Error(`unexpected prompt: ${message}`);
};

/** Answers every prompt with its default, as Enter would. */
const acceptDefaults: PromptFn = async (_message, defaultValue) => defaultValue;

/** The two ways to name a target that does not exist yet, and how the report names it. */
const NEW_TARGETS: readonly { label: string; flags: Partial<InitArgs>; display: string }[] = [
  { label: "--force-new", flags: { forceNew: true }, display: "old-bot" },
  { label: "a new --dir", flags: { dir: "some/new/path" }, display: "some/new/path" },
];

// --- --dry-run -----------------------------------------------------------------

describe("init --dry-run", () => {
  it.each(NEW_TARGETS)("creates no directory for $label", async ({ flags, display }) => {
    const code = await cmdInit({
      cwd: tmp,
      prompt: noPrompt,
      name: "Old Bot",
      framework: "custom",
      dryRun: true,
      ...flags,
    });
    expect(code).toBe(0);
    expect(stdout()).toContain(`--dry-run: would scaffold custom into ${display}`);
    expect(readdirSync(tmp)).toEqual([]);
  });

  it.each(NEW_TARGETS)(
    "creates nothing for $label without --framework",
    async ({ flags, display }) => {
      // Detection reads the target before the prompt, so it has to cope with
      // a directory that is not there rather than have it created to look.
      const code = await cmdInit({
        cwd: tmp,
        prompt: acceptDefaults,
        name: "Old Bot",
        dryRun: true,
        ...flags,
      });
      expect(code).toBe(0);
      expect(stdout()).toContain(`--dry-run: would scaffold anthropic into ${display}`);
      expect(readdirSync(tmp)).toEqual([]);
    },
  );
});
