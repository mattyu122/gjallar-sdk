/**
 * `gjallar init --dry-run` reports what a real run would do, and creates
 * nothing, not even the target directory. Mirrors `../tests/test_init_dry_run.py`:
 * pip created that directory before its dry-run check, so a dry run of
 * `--force-new` or of a new `--dir` left it behind, empty. The case pip's file
 * adds for a real run that stops at the framework prompt is init.test.ts's
 * "exits 130 with scripting guidance when no answer can be read".
 *
 * The report names the entry file a real run writes, whose extension follows
 * the package.json that run writes first, and its size in bytes. It used to
 * name only the framework and the target, and the skill directories of the
 * current directory whatever the target.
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

/** `init --name "Old Bot" --framework custom`, plus `flags`. */
const init = (flags: Partial<InitArgs>): Promise<number> =>
  cmdInit({ cwd: tmp, prompt: noPrompt, name: "Old Bot", framework: "custom", ...flags });

/** The two ways to name a target that does not exist yet, and the entry-file path the report names for each. */
const NEW_TARGETS: readonly { label: string; flags: Partial<InitArgs>; entry: string }[] = [
  { label: "--force-new", flags: { forceNew: true }, entry: "old-bot/gjallar_deploy.js" },
  { label: "a new --dir", flags: { dir: "some/new/path" }, entry: "some/new/path/gjallar_deploy.js" },
];

// --- --dry-run -----------------------------------------------------------------

describe("init --dry-run", () => {
  it.each(NEW_TARGETS)("creates no directory for $label", async ({ flags, entry }) => {
    expect(await init({ dryRun: true, ...flags })).toBe(0);
    expect(stdout()).toContain(`--dry-run: would write ${entry} (`);
    expect(readdirSync(tmp)).toEqual([]);
  });

  it.each(NEW_TARGETS)(
    "creates nothing for $label without --framework",
    async ({ flags, entry }) => {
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
      expect(stdout()).toContain(`--dry-run: would write ${entry} (`);
      expect(readdirSync(tmp)).toEqual([]);
    },
  );
});

// --- what the report says ------------------------------------------------------

/** The dry run's line for an entry file it would write: the path, then its size. */
const WOULD_WRITE = / {2}--dry-run: would write (\S+) \((\d+) bytes\)\n/;

/**
 * One case for each way the entry file's extension is decided: a package.json
 * `init` creates declares `"type": "module"`, one it merges into keeps the
 * `"type"` it has, and TypeScript is a tsconfig.json or a `typescript`
 * dependency. `--out` names the file outright.
 */
const PROJECTS: readonly {
  label: string;
  files: Readonly<Record<string, string | Buffer>>;
  flags?: Partial<InitArgs>;
  entry: string;
}[] = [
  { label: "an empty directory", files: {}, entry: "gjallar_deploy.js" },
  { label: "a tsconfig.json", files: { "tsconfig.json": "{}\n" }, entry: "gjallar_deploy.ts" },
  {
    label: "a package.json with no type",
    files: { "package.json": JSON.stringify({ name: "app" }) },
    entry: "gjallar_deploy.mjs",
  },
  {
    label: "a CommonJS TypeScript package",
    files: {
      "package.json": JSON.stringify({
        name: "app",
        type: "commonjs",
        devDependencies: { typescript: "^5.0.0" },
      }),
    },
    entry: "gjallar_deploy.mts",
  },
  {
    label: "an ESM package",
    files: { "package.json": JSON.stringify({ name: "app", type: "module" }) },
    entry: "gjallar_deploy.js",
  },
  {
    label: "a package.json that is not JSON",
    files: { "package.json": "{ not json" },
    entry: "gjallar_deploy.mjs",
  },
  {
    // Merged or left as it is, depending on whether init reads it strictly;
    // its "type" is the same either way.
    label: "a package.json that is not UTF-8",
    files: {
      "package.json": Buffer.from('{"name":"app","type":"module","author":"José"}', "latin1"),
    },
    entry: "gjallar_deploy.js",
  },
  { label: "--out", files: {}, flags: { out: "deploy/agent.js" }, entry: "deploy/agent.js" },
  { label: "--force-new", files: {}, flags: { forceNew: true }, entry: "old-bot/gjallar_deploy.js" },
  { label: "--dir", files: {}, flags: { dir: "x" }, entry: "x/gjallar_deploy.js" },
];

describe("init --dry-run's report", () => {
  it.each(PROJECTS)(
    "names the entry file a real run writes for $label, and its size",
    async ({ files, flags, entry }) => {
      for (const [name, content] of Object.entries(files)) {
        writeFileSync(join(tmp, name), content);
      }
      expect(await init({ dryRun: true, ...flags })).toBe(0);
      const reported = WOULD_WRITE.exec(stdout());
      expect(reported?.[1]).toBe(entry);

      expect(await init({ ...flags })).toBe(0);
      const written = readFileSync(join(tmp, entry));
      expect(written.length).toBe(Number(reported?.[2]));
      // What makes a count of characters wrong, so the case stays worth checking.
      expect(written.some((byte) => byte > 0x7f)).toBe(true);
    },
  );

  it("keeps an entry file that is already there", async () => {
    // A run without --force keeps it, so the dry run must not say it would
    // overwrite it.
    writeFileSync(join(tmp, "gjallar_deploy.js"), "// my agent\n");
    expect(await init({ dryRun: true })).toBe(0);
    expect(stdout()).toContain(
      "  --dry-run: would keep gjallar_deploy.js (already present; pass --force to overwrite it)\n",
    );
    expect(stdout()).not.toContain("would overwrite");
  });

  it("overwrites an entry file that is already there with --force", async () => {
    writeFileSync(join(tmp, "gjallar_deploy.js"), "// my agent\n");
    expect(await init({ dryRun: true, force: true })).toBe(0);
    expect(stdout()).toMatch(/ {2}--dry-run: would overwrite gjallar_deploy\.js \(\d+ bytes\)\n/);
  });

  it.each([
    { label: "the current directory", flags: {}, where: ".claude/skills and .agents/skills" },
    {
      label: "--force-new",
      flags: { forceNew: true },
      where: "old-bot/.claude/skills and old-bot/.agents/skills",
    },
    { label: "--dir", flags: { dir: "x" }, where: "x/.claude/skills and x/.agents/skills" },
  ] as const)("names the skill directories inside the target for $label", async ({ flags, where }) => {
    // Where a real run writes the skill. This named the current directory's
    // for every target.
    expect(await init({ dryRun: true, ...flags })).toBe(0);
    expect(stdout()).toContain(`  --dry-run: would write the gjallar-agent skill under ${where}\n`);
  });
});
