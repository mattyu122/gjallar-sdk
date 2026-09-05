/**
 * What `gjallar init` writes — the entry file, and the files around it.
 *
 * Mirror of the Python suite's `tests/test_scaffold.py`. The entry file is one
 * artifact regardless of what it lands next to: scaffolding into an empty
 * directory and into a repository that already has a `package.json` must
 * produce the same `gjallar_deploy.<ext>`, byte for byte. That used to be
 * parity between two commands, `init` and `wrap`; 0.23.0 removed the second
 * name and the property is now about the two situations one command meets.
 *
 * The rest pins the files init adds around the entry: every run line in them
 * must name the entry file that was actually written.
 *
 * Hermetic: every case runs inside fresh `os.tmpdir()` directories passed via
 * `cwd`; prompts are injected; stdin is never read.
 */

import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ADAPTER_BASENAME, CHOOSE_ONLY_FRAMEWORKS } from "../src/adapters.js";
import { cmdInit } from "../src/commands/init.js";

let dirs: string[] = [];

function scratch(prefix: string): string {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  dirs.push(dir);
  return dir;
}

beforeEach(() => {
  vi.spyOn(process.stdout, "write").mockImplementation((() => true) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
  dirs = [];
});

/** Every metadata flag, so nothing falls to a prompt or a placeholder. */
const METADATA = {
  name: "Bella Italia",
  description: "Italian restaurant.",
  capabilities: "reservations,menu",
  industry: "restaurant",
};

/**
 * The default path: only the flags an operator is likely to type. With no
 * `--capabilities` the scaffolder falls to an empty list, which must still
 * land on the renderer's placeholder Action rather than nothing.
 */
const MINIMAL_METADATA = {
  name: "Bella Italia",
  description: "Italian restaurant.",
  industry: "restaurant",
};

const ENTRY = `${ADAPTER_BASENAME}.js`;

const noPrompt = async (message: string): Promise<string> => {
  throw new Error(`unexpected prompt: ${message}`);
};

/**
 * A directory that already has a manifest — the "adding Gjallar to an agent I
 * already have" case. It declares `"type": "module"` because a manifest that
 * omits it means CommonJS, which makes the scaffolder pick `.mjs` instead;
 * that choice is covered in `init.test.ts` and would only add noise here.
 */
function existingProject(): string {
  const dir = scratch("gjallar-existing-");
  writeFileSync(join(dir, "package.json"), JSON.stringify({ type: "module" }));
  return dir;
}

const PARITY_FRAMEWORKS = ["custom", ...CHOOSE_ONLY_FRAMEWORKS].filter(
  (id, i, all) => all.indexOf(id) === i,
);

describe("what gjallar init writes", () => {
  it.each(PARITY_FRAMEWORKS)(
    "%s: the entry file is the same in an empty and an existing project",
    async (framework) => {
    const freshDir = scratch("gjallar-fresh-");
    const existingDir = existingProject();

    expect(
      await cmdInit({ ...METADATA, framework, cwd: freshDir, prompt: noPrompt }),
    ).toBe(0);
    expect(await cmdInit({ ...METADATA, framework, cwd: existingDir, yes: true })).toBe(0);

    const fromFresh = readFileSync(join(freshDir, ENTRY), "utf8");
    const fromExisting = readFileSync(join(existingDir, ENTRY), "utf8");
    expect(fromFresh).toBe(fromExisting);
    // And it is the defineAgent shape, reading publicUrl from the environment.
    expect(fromFresh).toContain("export const agent = defineAgent({");
    expect(fromFresh).toContain('publicUrl: process.env["GJALLAR_PUBLIC_URL"] ?? null');
    expect(fromFresh).toContain("brain: handler");
  });

  it.each(PARITY_FRAMEWORKS)(
    "%s: and the same when only name/description/industry are given",
    async (framework) => {
      const freshDir = scratch("gjallar-fresh-");
      const existingDir = existingProject();

      expect(
        await cmdInit({ ...MINIMAL_METADATA, framework, cwd: freshDir, prompt: noPrompt }),
      ).toBe(0);
      expect(await cmdInit({ ...MINIMAL_METADATA, framework, cwd: existingDir, yes: true })).toBe(0);

      const fromFresh = readFileSync(join(freshDir, ENTRY), "utf8");
      const fromExisting = readFileSync(join(existingDir, ENTRY), "utf8");
      expect(fromFresh).toBe(fromExisting);
      // Neither side invents a capability TODO the other does not: both
      // promote the renderer's placeholder Action.
      expect(fromFresh).toContain('id: "your_capability_id"');
      expect(fromFresh).not.toMatch(/id: "TODO:/);
    },
  );

  it("writes the entry file and the project files in both situations", async () => {
    const freshDir = scratch("gjallar-fresh-");
    const existingDir = existingProject();
    await cmdInit({ ...METADATA, framework: "custom", cwd: freshDir, prompt: noPrompt });
    await cmdInit({ ...METADATA, framework: "custom", cwd: existingDir, yes: true });

    const projectFiles = ["Dockerfile", "package.json", ".env.example", ".gitignore"];
    for (const file of projectFiles) {
      expect(existsSync(join(freshDir, file)), `fresh missing ${file}`).toBe(true);
    }
    // The project files are added in an existing repository too. What keeps
    // that repository safe is the write-if-absent rule, not a separate verb.
    for (const file of projectFiles) {
      expect(existsSync(join(existingDir, file)), `existing missing ${file}`).toBe(true);
    }
    // The old `main.js` entry is gone from init's output.
    expect(existsSync(join(freshDir, "main.js"))).toBe(false);
  });

  it("names the entry file that was actually written in every run line", async () => {
    const freshDir = scratch("gjallar-fresh-");
    await cmdInit({ ...METADATA, framework: "custom", cwd: freshDir, prompt: noPrompt });

    expect(readFileSync(join(freshDir, "Dockerfile"), "utf8")).toContain(
      `CMD ["node", "${ENTRY}"]`,
    );
    const pkg = JSON.parse(readFileSync(join(freshDir, "package.json"), "utf8")) as {
      main: string;
      scripts: { start: string };
    };
    expect(pkg.main).toBe(ENTRY);
    expect(pkg.scripts.start).toBe(`node ${ENTRY}`);
  });

  it("ships a GJALLAR_PUBLIC_URL line in .env.example", async () => {
    const freshDir = scratch("gjallar-fresh-");
    await cmdInit({ ...METADATA, framework: "custom", cwd: freshDir, prompt: noPrompt });
    const env = readFileSync(join(freshDir, ".env.example"), "utf8");
    // The line sits directly under a comment that explains it.
    expect(env).toMatch(/(^|\n)#[^\n]+\nGJALLAR_PUBLIC_URL=\n/);
  });
});
