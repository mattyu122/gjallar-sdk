/**
 * `gjallar init` refuses a target that exists and is not a directory.
 * Mirrors `../tests/test_init_file_target.py`: npm's dry run reported success
 * there, and its real run failed only at its mkdir, after the framework
 * prompt; pip crashed with a traceback. Both now print one error line and
 * exit 1 as soon as the target is known: after the name, which `--force-new`
 * names it after, and before the framework prompt and the dry-run report.
 *
 * Hermetic: every case runs inside a fresh `os.tmpdir()` directory passed via
 * `cwd`, and prompts are injected — the real HOME, cwd, and stdin are never
 * touched.
 */

import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { cmdInit } from "../src/commands/init.js";
import type { InitArgs, PromptFn } from "../src/commands/init.js";

// --- fixtures ----------------------------------------------------------------

let tmp: string;
let stdoutLines: string[];

beforeEach(() => {
  tmp = mkdtempSync(join(tmpdir(), "gjallar-init-file-target-"));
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

/** The two ways to name a target, and the path each one resolves to. */
const FILE_TARGETS: readonly { label: string; flags: Partial<InitArgs>; target: string }[] = [
  { label: "--dir", flags: { dir: "somefile" }, target: "somefile" },
  { label: "--force-new", flags: { forceNew: true }, target: "old-bot" },
];
const MODES = [
  { mode: "a real run", dryRun: false },
  { mode: "a dry run", dryRun: true },
] as const;

// --- the refusal ---------------------------------------------------------------

describe.each(MODES)("init, in $mode, with a target that is a file", ({ dryRun }) => {
  it.each(FILE_TARGETS)("refuses $label and writes nothing", async ({ flags, target }) => {
    writeFileSync(join(tmp, target), "keep me\n");

    const code = await cmdInit({
      cwd: tmp,
      prompt: noPrompt,
      name: "Old Bot",
      framework: "custom",
      dryRun,
      ...flags,
    });

    expect(code).toBe(1);
    expect(stdout()).toContain(`  error: ${target} exists and is not a directory.\n`);
    expect(stdout()).not.toContain("--dry-run:");
    expect(readdirSync(tmp)).toEqual([target]);
    expect(readFileSync(join(tmp, target), "utf8")).toBe("keep me\n");
  });

  it("refuses it before the framework prompt", async () => {
    // Without --framework the next step would be the prompt, which an
    // operator should not have to answer for a run that cannot succeed.
    writeFileSync(join(tmp, "somefile"), "keep me\n");

    const code = await cmdInit({
      cwd: tmp,
      prompt: noPrompt,
      name: "Old Bot",
      dir: "somefile",
      dryRun,
    });

    expect(code).toBe(1);
    expect(stdout()).toContain("  error: somefile exists and is not a directory.\n");
  });
});

describe("init without --name, with a target that is a file", () => {
  it.each(FILE_TARGETS)("asks only for the name before refusing $label", async ({ flags, target }) => {
    // --force-new names its target after the agent, so the name comes first;
    // nothing after it is asked. pip: tests/test_init_file_target.py.
    writeFileSync(join(tmp, target), "keep me\n");
    const asked: string[] = [];
    const prompt: PromptFn = async (message) => {
      asked.push(message);
      return "Old Bot";
    };

    expect(await cmdInit({ cwd: tmp, prompt, ...flags })).toBe(1);
    expect(asked).toEqual(["Name"]);
    expect(stdout()).toContain(`  error: ${target} exists and is not a directory.\n`);
  });
});
