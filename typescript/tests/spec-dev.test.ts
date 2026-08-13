/**
 * `gjallar spec` + `gjallar dev` tests.
 *
 * Mirrors the Python suite's `test_gjallar_spec_prints_ahp_spec` and
 * `test_cmd_dev_errors_when_entry_missing` in `tests/test_cli.py`, plus the
 * packaging guards the npm port needs that Python gets from hatch
 * (`files` must ship the markdown; the copy must not drift from the
 * canonical `docs/protocols/GJALLAR-spec.md`).
 *
 * Hermetic: every filesystem write happens under an `os.tmpdir()` scratch
 * directory, no network, no reads or writes anywhere near the real HOME.
 */

import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  CANONICAL_SPEC_URL,
  SPEC_SEARCH_PATHS,
  cmdSpec,
  readBundledSpec,
} from "../src/commands/spec.js";
import { DEFAULT_DEV_ENTRY, cmdDev } from "../src/commands/dev.js";

// --- fixtures ----------------------------------------------------------------

/** `<repo>/typescript` — this file lives at `<repo>/typescript/tests/`. */
const PKG_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const REPO_ROOT = resolve(PKG_ROOT, "..");

let stdoutChunks: string[];
const stdout = (): string => stdoutChunks.join("");

beforeEach(() => {
  stdoutChunks = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    stdoutChunks.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
});

/** Run `fn` with cwd pointed at a fresh scratch dir, then clean up. */
async function inTempDir(fn: (dir: string) => Promise<void>): Promise<void> {
  const dir = mkdtempSync(join(tmpdir(), "gjallar-dev-"));
  const previousCwd = process.cwd();
  try {
    process.chdir(dir);
    await fn(dir);
  } finally {
    process.chdir(previousCwd);
    rmSync(dir, { recursive: true, force: true });
  }
}

/** Write a silent Node script that exits with `code`. */
function writeExitScript(dir: string, name: string, code: number): void {
  writeFileSync(join(dir, name), `process.exit(${code});\n`, "utf8");
}

// --- gjallar spec ------------------------------------------------------------

describe("gjallar spec", () => {
  it("prints the bundled Gjallar spec markdown", async () => {
    const rc = await cmdSpec();
    const out = stdout();

    expect(rc).toBe(0);
    // The spec is markdown — verify the canonical headings + key route paths
    // appear so we know the content (not just an empty file) made it into the
    // package. Same assertions as the Python test.
    expect(out).toContain("Gjallar Protocol — Specification");
    expect(out).toContain("/.well-known/gjallar.json");
    expect(out).toContain("POST /a2a");
    expect(out).toContain("message/send");
    expect(out).toContain("-32601");
    // Reference implementations must be included — Go + Node.
    expect(out).toContain("func main()");
    expect(out).toContain("http.createServer");
  });

  it("falls back to the canonical URL instead of crashing", async () => {
    const rc = await cmdSpec({}, { readSpec: () => null });

    expect(rc).toBe(1);
    expect(stdout()).toContain("bundled Gjallar spec not found");
    expect(stdout()).toContain(CANONICAL_SPEC_URL);
  });

  it("returns null (never throws) when no candidate path is readable", () => {
    const missing = join(tmpdir(), "gjallar-does-not-exist", "GJALLAR-spec.md");
    expect(readBundledSpec([missing])).toBeNull();
    // A directory in the way must be swallowed the same way a missing file is.
    expect(readBundledSpec([tmpdir()])).toBeNull();
  });

  it("resolves the markdown at the package root from the src/ layout", () => {
    expect(SPEC_SEARCH_PATHS[0]).toBe(join(PKG_ROOT, "GJALLAR-spec.md"));
    expect(existsSync(join(PKG_ROOT, "GJALLAR-spec.md"))).toBe(true);
  });

  it("keeps src/ and dist/ at the same depth so one lookup covers both", () => {
    // src/commands/spec.ts -> dist/commands/spec.js. The runtime lookup walks
    // two levels up to the package root; that only holds while tsc preserves
    // the nesting. Anti-regression on tsconfig, not on the command.
    const tsconfig = JSON.parse(readFileSync(join(PKG_ROOT, "tsconfig.json"), "utf8")) as {
      compilerOptions: { rootDir: string; outDir: string };
    };
    expect(tsconfig.compilerOptions.rootDir).toBe("src");
    expect(tsconfig.compilerOptions.outDir).toBe("dist");
  });

  it("ships the markdown in the npm tarball", () => {
    // Anti-regression: dropping this from `files` publishes a package whose
    // `gjallar spec` can only ever print the fallback URL.
    const pkg = JSON.parse(readFileSync(join(PKG_ROOT, "package.json"), "utf8")) as {
      files: string[];
    };
    expect(pkg.files).toContain("GJALLAR-spec.md");
  });

  it("does not drift from the canonical docs/protocols copy", () => {
    // Only meaningful inside the repo checkout; the published tarball has no
    // docs/ tree, and neither does a consumer's node_modules.
    const canonical = join(REPO_ROOT, "docs", "protocols", "GJALLAR-spec.md");
    if (!existsSync(canonical)) return;
    expect(readFileSync(join(PKG_ROOT, "GJALLAR-spec.md"), "utf8")).toBe(
      readFileSync(canonical, "utf8"),
    );
  });

  it("works from the built dist/ layout too", async () => {
    const built = join(PKG_ROOT, "dist", "commands", "spec.js");
    if (!existsSync(built)) return; // not built yet — `npm run build` covers it
    const mod = (await import(pathToFileURL(built).href)) as { cmdSpec: () => Promise<number> };
    expect(await mod.cmdSpec()).toBe(0);
    expect(stdout()).toContain("Gjallar Protocol — Specification");
  });
});

// --- gjallar dev -------------------------------------------------------------

describe("gjallar dev", () => {
  it("errors with an actionable message when the entry is missing", async () => {
    await inTempDir(async () => {
      expect(await cmdDev({ entry: "missing.js" })).toBe(1);
      const out = stdout();
      expect(out).toContain("missing.js not found");
      expect(out).toContain("gjallar init");
      // Node guidance, never `main.py`.
      expect(out).toContain("--entry path/to/main.js");
      expect(out).not.toContain(".py");
    });
  });

  it("defaults the entry to main.js", async () => {
    await inTempDir(async () => {
      expect(DEFAULT_DEV_ENTRY).toBe("main.js");
      expect(await cmdDev()).toBe(1);
      expect(stdout()).toContain("main.js not found");
    });
  });

  it("names an entry that does exist when the requested one does not", async () => {
    await inTempDir(async (dir) => {
      writeExitScript(dir, "gjallar_deploy.js", 0);
      expect(await cmdDev()).toBe(1);
      expect(stdout()).toContain("--entry gjallar_deploy.js");
    });
  });

  it("omits the hint when there is no known alternative", async () => {
    await inTempDir(async (dir) => {
      writeFileSync(join(dir, "server.js"), "", "utf8");
      expect(await cmdDev()).toBe(1);
      expect(stdout()).not.toContain("hint:");
    });
  });

  it("runs the entry and returns its exit code", async () => {
    await inTempDir(async (dir) => {
      writeExitScript(dir, "main.js", 0);
      expect(await cmdDev()).toBe(0);
    });
  });

  it("propagates a non-zero exit code from the agent", async () => {
    await inTempDir(async (dir) => {
      writeExitScript(dir, "main.js", 7);
      expect(await cmdDev()).toBe(7);
    });
  });

  it("honours --entry for a nested and an absolute path", async () => {
    await inTempDir(async (dir) => {
      mkdirSync(join(dir, "src"));
      writeExitScript(dir, join("src", "entry.js"), 3);
      expect(await cmdDev({ entry: join("src", "entry.js") })).toBe(3);
      // Absolute paths work too — resolve() is a no-op on those.
      expect(await cmdDev({ entry: join(dir, "src", "entry.js") })).toBe(3);
    });
  });

  it("runs the agent in the current working directory", async () => {
    await inTempDir(async (dir) => {
      // Dynamic import keeps the fixture valid as both CJS and ESM, whatever
      // the scratch dir's nearest package.json says.
      writeFileSync(
        join(dir, "main.js"),
        "import('node:fs').then((fs) => { fs.writeFileSync('ran.txt', 'ok'); });\n",
        "utf8",
      );
      expect(await cmdDev()).toBe(0);
      expect(existsSync(join(dir, "ran.txt"))).toBe(true);
    });
  });
});
