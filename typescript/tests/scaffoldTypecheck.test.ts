/**
 * The TypeScript entry file `gjallar init` writes has to compile in the
 * operator's project, not only run.
 *
 * `init.test.ts` gates the JavaScript variant on `node --check`. Nothing gated
 * the TypeScript one on a compiler, and the anthropic template failed
 * `tsc --noEmit` under `strict` in every project, ESM ones included: its key
 * comes from `process.env` as `string | undefined`, and the startup check does
 * not narrow it inside `async function handler`, a hoisted declaration that
 * TypeScript cannot assume runs after the check. No assertion on the rendered
 * text could see that; only a compiler can.
 *
 * So this runs this package's own `tsc` over every template whose file needs
 * nothing but the SDK, in one throwaway project set up the way a strict Node
 * project is. The other templates import their framework and the operator's
 * own module, and neither exists here. One project, because the SDK source and
 * the libraries are most of the work: the templates pay for them once, and tsc
 * names the file of every error it prints.
 */

import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it } from "vitest";

import { ADAPTER_BASENAME, renderAdapter } from "../src/adapters.js";

const PACKAGE_ROOT = fileURLToPath(new URL("..", import.meta.url));
const TSC = createRequire(import.meta.url).resolve("typescript/bin/tsc");

/** Every template whose entry file imports nothing but the SDK. */
const SELF_CONTAINED = ["anthropic", "openai", "custom"] as const;

const ENTRY_FILES = SELF_CONTAINED.map((framework) => `${framework}/${ADAPTER_BASENAME}.ts`);

/**
 * The bug report's settings, plus `noUncheckedIndexedAccess`, which both
 * `tsc --init` and this package's own tsconfig turn on. Each of them also holds
 * for the SDK's source: `paths` compiles it into the same program in place of
 * the published package, so nothing has to be built first.
 */
const TSCONFIG = {
  compilerOptions: {
    module: "nodenext",
    strict: true,
    noUncheckedIndexedAccess: true,
    types: ["node"],
    skipLibCheck: true,
    noEmit: true,
    paths: { "gjallar-sdk": [join(PACKAGE_ROOT, "src", "index.ts")] },
  },
  files: ENTRY_FILES,
};

/** Two capabilities, so the actions array holds both an `Action` and a bare id. */
const RENDER = {
  name: "Bella Italia",
  description: "Italian restaurant.",
  industry: "restaurant",
  capabilities: ["reservations", "menu"],
  lang: "ts",
} as const;

let project: string | undefined;

afterEach(() => {
  if (project !== undefined) rmSync(project, { recursive: true, force: true });
  project = undefined;
});

describe("the TypeScript entry file gjallar init writes", () => {
  it(
    "compiles under strict for every template that needs only the SDK",
    () => {
      project = mkdtempSync(join(tmpdir(), "gjallar-tsc-"));
      // What init writes: it makes a `.ts` file ESM, where the entry's
      // top-level `await` and `import.meta` are legal.
      writeFileSync(join(project, "package.json"), JSON.stringify({ type: "module" }));
      writeFileSync(join(project, "tsconfig.json"), JSON.stringify(TSCONFIG));
      // @types/node, found where an operator's own install puts it.
      symlinkSync(join(PACKAGE_ROOT, "node_modules"), join(project, "node_modules"), "junction");
      for (const framework of SELF_CONTAINED) {
        mkdirSync(join(project, framework));
        writeFileSync(join(project, framework, `${ADAPTER_BASENAME}.ts`), renderAdapter(framework, RENDER));
      }

      const tsc = spawnSync(process.execPath, [TSC, "--pretty", "false"], {
        cwd: project,
        encoding: "utf8",
      });

      // Every error line opens with the template's directory, e.g.
      // "anthropic/gjallar_deploy.ts(41,5): error TS2769: ...".
      expect({ status: tsc.status, output: `${tsc.stdout}${tsc.stderr}` }).toEqual({
        status: 0,
        output: "",
      });
    },
    // One tsc run over the SDK source and @types/node: a few seconds on an
    // idle machine, many times that on a loaded CI runner.
    120_000,
  );
});
