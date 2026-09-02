/**
 * `gjallar init` / `gjallar wrap` parity — the entry file is ONE artifact.
 *
 * Mirror of the Python suite's `tests/test_scaffold_parity.py`. Both commands
 * render `gjallar_deploy.<ext>` through the same adapter renderer, so for the
 * same framework and the same metadata flags the two files must be
 * byte-identical. `init` differs only by additionally writing the project
 * every run line in those files must name the entry file that was actually
 * written.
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

/** The flags both commands accept, so the rendered metadata is identical. */
const METADATA = {
  name: "Bella Italia",
  description: "Italian restaurant.",
  capabilities: "reservations,menu",
  industry: "restaurant",
};

/**
 * The default path: only the flags an operator is likely to type. With no
 * `--capabilities`, init falls to its empty list and non-interactive wrap to
 * `[]`; both must land on the same placeholder Action.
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
 * `wrap` never creates a `package.json`, and an ESM-less directory makes it
 * pick `.mjs`. `init` writes `"type": "module"` before rendering the entry, so
 * the wrap side gets the same manifest `init` would have produced.
 */
function wrapProject(): string {
  const dir = scratch("gjallar-parity-wrap-");
  writeFileSync(join(dir, "package.json"), JSON.stringify({ type: "module" }));
  return dir;
}

const PARITY_FRAMEWORKS = ["custom", ...CHOOSE_ONLY_FRAMEWORKS].filter(
  (id, i, all) => all.indexOf(id) === i,
);

describe("init / wrap entry-file parity", () => {
  it.each(PARITY_FRAMEWORKS)("%s: init and wrap write byte-identical entry files", async (framework) => {
    const initDir = scratch("gjallar-parity-init-");
    const wrapDir = wrapProject();

    expect(
      await cmdInit({ ...METADATA, framework, cwd: initDir, prompt: noPrompt }),
    ).toBe(0);
    expect(await cmdInit({ ...METADATA, framework, cwd: wrapDir, yes: true })).toBe(0);

    const fromInit = readFileSync(join(initDir, ENTRY), "utf8");
    const fromWrap = readFileSync(join(wrapDir, ENTRY), "utf8");
    expect(fromInit).toBe(fromWrap);
    // And it is the defineAgent shape, reading publicUrl from the environment.
    expect(fromInit).toContain("export const agent = defineAgent({");
    expect(fromInit).toContain('publicUrl: process.env["GJALLAR_PUBLIC_URL"] ?? null');
    expect(fromInit).toContain("brain: handler");
  });

  it.each(PARITY_FRAMEWORKS)(
    "%s: init and wrap agree when only name/description/industry are given",
    async (framework) => {
      const initDir = scratch("gjallar-parity-init-");
      const wrapDir = wrapProject();

      expect(
        await cmdInit({ ...MINIMAL_METADATA, framework, cwd: initDir, prompt: noPrompt }),
      ).toBe(0);
      expect(await cmdInit({ ...MINIMAL_METADATA, framework, cwd: wrapDir, yes: true })).toBe(0);

      const fromInit = readFileSync(join(initDir, ENTRY), "utf8");
      const fromWrap = readFileSync(join(wrapDir, ENTRY), "utf8");
      expect(fromInit).toBe(fromWrap);
      // Neither side invents a capability TODO the other does not: both
      // promote the renderer's placeholder Action.
      expect(fromInit).toContain('id: "your_capability_id"');
      expect(fromInit).not.toMatch(/id: "TODO:/);
    },
  );

  it("both verbs write the entry file and the project files", async () => {
    const initDir = scratch("gjallar-parity-init-");
    const wrapDir = wrapProject();
    await cmdInit({ ...METADATA, framework: "custom", cwd: initDir, prompt: noPrompt });
    await cmdInit({ ...METADATA, framework: "custom", cwd: wrapDir, yes: true });

    const projectFiles = ["Dockerfile", "package.json", ".env.example", ".gitignore"];
    for (const file of projectFiles) {
      expect(existsSync(join(initDir, file)), `init missing ${file}`).toBe(true);
    }
    // Both verbs are one command, so both add the project files. What keeps
    // an existing repository safe is the write-if-absent rule, not the verb.
    for (const file of projectFiles) {
      expect(existsSync(join(wrapDir, file)), `wrap missing ${file}`).toBe(true);
    }
    // The old `main.js` entry is gone from init's output.
    expect(existsSync(join(initDir, "main.js"))).toBe(false);
  });

  it("names the entry file that was actually written in every run line", async () => {
    const initDir = scratch("gjallar-parity-init-");
    await cmdInit({ ...METADATA, framework: "custom", cwd: initDir, prompt: noPrompt });

    expect(readFileSync(join(initDir, "Dockerfile"), "utf8")).toContain(
      `CMD ["node", "${ENTRY}"]`,
    );
    const pkg = JSON.parse(readFileSync(join(initDir, "package.json"), "utf8")) as {
      main: string;
      scripts: { start: string };
    };
    expect(pkg.main).toBe(ENTRY);
    expect(pkg.scripts.start).toBe(`node ${ENTRY}`);
  });

  it("ships a GJALLAR_PUBLIC_URL line in .env.example", async () => {
    const initDir = scratch("gjallar-parity-init-");
    await cmdInit({ ...METADATA, framework: "custom", cwd: initDir, prompt: noPrompt });
    const env = readFileSync(join(initDir, ".env.example"), "utf8");
    // The line sits directly under a comment that explains it.
    expect(env).toMatch(/(^|\n)#[^\n]+\nGJALLAR_PUBLIC_URL=\n/);
  });
});
