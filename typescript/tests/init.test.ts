/**
 * `gjallar init` tests — mirrors the Python suite's init section in
 * `../tests/test_cli.py` (slug + scaffold shape, target-directory rules,
 * additive/idempotent writes, TODO placeholders, framework selection and the
 * deprecated `--provider` alias), plus the Node-specific contracts:
 * `"type": "module"` in package.json and a node_modules `.gitignore` entry.
 *
 * The entry file `init` writes is `gjallar_deploy.<ext>`; what that file
 * contains, and that it is the same whether the directory was empty or
 * already a project, lives in `scaffoldOutput.test.ts`. What is pinned here
 * is `init`'s own behaviour around that file.
 *
 * Hermetic: every case runs inside a fresh `os.tmpdir()` directory passed via
 * `cwd`, and prompts are injected — the real HOME, cwd, and stdin are never
 * touched.
 */

import { execFileSync } from "node:child_process";
import {
  chmodSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { constants as osConstants, tmpdir } from "node:os";
import { basename, dirname, join } from "node:path";
import { Readable } from "node:stream";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PROVIDER_ALIASES, cmdInit, detectExistingProject, looksEmpty } from "../src/commands/init.js";
import type { InitArgs, PromptFn } from "../src/commands/init.js";
import { skillPath } from "../src/commands/skill.js";
import {
  SDK_DEPENDENCY_RANGE,
  dockerfile,
  envExample,
  mergeGitignore,
  mergePackageJson,
  packageJson,
  slugify,
} from "../src/templates.js";

// `renameSync` and `writeFileSync` are the real ones unless a test makes one
// fail for one file: `failRenameOnto` stops a rename the way pip's
// test_atomic_write_no_partial_file_on_interrupt makes `os.replace` fail,
// and the --force and failed-write blocks throw a system error, as pip's
// patched `Path.write_text` does, which init reports and exits 1 on.
vi.mock("node:fs", async (importOriginal) => {
  const actual = await importOriginal<typeof import("node:fs")>();
  return {
    ...actual,
    renameSync: vi.fn(actual.renameSync),
    writeFileSync: vi.fn(actual.writeFileSync),
  };
});

/** An error shaped as Node's fs throws one: code, errno, syscall, and
 * libuv's words in the message. A write that fails after the open carries no
 * `path`. */
const systemError = (code: string, words: string, syscall: string): NodeJS.ErrnoException =>
  Object.assign(new Error(`${code}: ${words}, ${syscall}`), {
    code,
    errno: -(osConstants.errno as Record<string, number>)[code]!,
    syscall,
  });

// --- fixtures ----------------------------------------------------------------

let tmp: string;
let stdoutLines: string[];

beforeEach(() => {
  tmp = mkdtempSync(join(tmpdir(), "gjallar-init-"));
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

const read = (...parts: string[]): string => readFileSync(join(tmp, ...parts), "utf8");

const ENTRY = "gjallar_deploy.js";

const args = (overrides: Partial<InitArgs> = {}): InitArgs => ({
  cwd: tmp,
  prompt: noPrompt,
  ...overrides,
});

/**
 * Make the rename onto any file called `name` fail, as a kill or a full disk
 * would stop it; every other rename goes through. pip's `_fail_replace_onto`
 * does the same (tests/test_cli.py).
 */
async function failRenameOnto(name: string): Promise<void> {
  const actual = await vi.importActual<typeof import("node:fs")>("node:fs");
  vi.mocked(renameSync).mockImplementation((from, to) => {
    if (basename(String(to)) === name) throw new Error("simulated kill");
    actual.renameSync(from, to);
  });
}

// --- slug --------------------------------------------------------------------

describe("slugify", () => {
  it("normalizes names the way Python's _slug does", () => {
    expect(slugify("Bella Italia")).toBe("bella-italia");
    expect(slugify("Mario's Barbershop!")).toBe("mario-s-barbershop");
    expect(slugify("")).toBe("agent");
    expect(slugify("---")).toBe("agent");
  });
});

// --- scaffold shape ----------------------------------------------------------

describe("cmdInit scaffold shape", () => {
  it("writes an anthropic scaffold into --dir", async () => {
    const code = await cmdInit(
      args({
        name: "Bella Italia",
        description: "Italian restaurant",
        capabilities: "reservations,menu",
        framework: "anthropic",
        dir: "bella-italia",
      }),
    );
    expect(code).toBe(0);

    const entry = read("bella-italia", ENTRY);
    expect(entry).toContain(
      'import { Action, defineAgent, resolvePort, setGjallarLogLevel } from "gjallar-sdk";',
    );
    expect(entry).toContain('name: "Bella Italia"');
    expect(entry).toContain('id: "reservations"');
    expect(entry).toContain('"menu"');
    expect(entry).toContain("ANTHROPIC_API_KEY");
    expect(entry).toContain("https://api.anthropic.com/v1/messages");
    // `Probe` was removed from the package in 0.20.0, and until then the
    // scaffold carried a commented-out `Action` + `Probe` block. The live
    // `Action` scaffold below is the real thing; what must never come back is
    // a stale import or a commented-out remnant.
    expect(entry).not.toContain("Probe");
    expect(entry).not.toContain("--probes");
    expect(entry).toContain("new Action({");
    expect(entry).not.toMatch(/^\s*\/\/.*new Action\(\{/m);
    // $PORT is honoured through resolvePort(), which reads it.
    expect(entry).toContain("resolvePort(null)");

    for (const f of ["package.json", ".gitignore", "Dockerfile", ".env.example"]) {
      expect(existsSync(join(tmp, "bella-italia", f)), `missing ${f}`).toBe(true);
    }
    // Regression guard (Python 0.8.0a4): no host-specific configs by default.
    expect(existsSync(join(tmp, "bella-italia", "fly.toml"))).toBe(false);
    expect(existsSync(join(tmp, "bella-italia", "requirements.txt"))).toBe(false);
    // The pre-unification entry name is gone.
    expect(existsSync(join(tmp, "bella-italia", "main.js"))).toBe(false);
  });

  it("emits Node commands, never Python ones", async () => {
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "x" }))).toBe(0);
    const files = [read("x", ENTRY), read("x", "Dockerfile"), stdout()].join(
      "\n",
    );
    expect(files).not.toMatch(/pip install|python main\.py|requirements\.txt/);
    expect(read("x", "Dockerfile")).toContain(`CMD ["node", "${ENTRY}"]`);
    expect(stdout()).toContain("npm install");
    expect(stdout()).toContain(`node ${ENTRY}`);
    expect(stdout()).toContain("gjallar verify http://localhost:8080");
  });

  it("never tells a TypeScript project to run its entry with plain node", async () => {
    // Node 20 (the Dockerfile's base) and 22 before 22.18 cannot load a .ts
    // file, so every line that runs the entry goes through tsx — the
    // --env-file one in .env.example included.
    writeFileSync(join(tmp, "tsconfig.json"), "{}");
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    const envFile = read(".env.example");
    expect(envFile).toContain("`npx tsx --env-file=.env gjallar_deploy.ts`");
    const written = [envFile, read("Dockerfile"), read("package.json"), stdout()].join("\n");
    expect(written).not.toMatch(/\bnode (--env-file=\S+ )?gjallar_deploy\.ts\b/);
  });

  it.each(["anthropic", "openai", "custom"])("%s: the generated entry file parses as ESM", async (framework) => {
    expect(await cmdInit(args({ name: "X", framework, dir: "x" }))).toBe(0);
    // `node --check` parses without resolving imports — the syntax gate. The
    // scaffold's package.json declares "type": "module", which is what makes
    // the file's top-level `await` legal.
    expect(() => execFileSync(process.execPath, ["--check", join(tmp, "x", ENTRY)])).not.toThrow();
  });

  it("uses the openai template when asked", async () => {
    expect(await cmdInit(args({ name: "X", framework: "openai", dir: "x" }))).toBe(0);
    const entry = read("x", ENTRY);
    expect(entry).toContain("OPENAI_API_KEY");
    expect(entry).toContain("/chat/completions");
    expect(stdout()).toContain("export OPENAI_API_KEY=...");
    expect(read("x", ".env.example")).toContain("OPENAI_API_KEY=");
  });

  // Parity with Python's test_cmd_init_marks_the_system_prompt_as_a_todo.
  // The scaffold promises that any value starting with "TODO:" still needs
  // the operator's attention. The system prompt shapes every single response,
  // so shipping it as a finished-looking "You are X." made it the one field
  // that promise did not cover.
  it.each(["anthropic", "openai"])("marks the %s scaffold's system prompt as a TODO", async (framework) => {
    expect(await cmdInit(args({ name: "Bella", framework, dir: "x" }))).toBe(0);
    expect(read("x", ENTRY)).toContain('const SYSTEM = "TODO: You are Bella. Add 2-3 sentences');
  });

  it("ships an echo handler stub for the custom framework", async () => {
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "x" }))).toBe(0);
    const entry = read("x", ENTRY);
    expect(entry).toContain("async function handler(message, ctx)");
    expect(entry).toContain("TODO: replace with your agent invocation");
    expect(entry).not.toContain("API_KEY");
  });

  it("accepts any framework from the adapter table", async () => {
    expect(await cmdInit(args({ name: "X", framework: "mastra", dir: "x" }))).toBe(0);
    expect(read("x", ENTRY)).toContain("await myAgent.generate(message)");
    // The entry imports the framework; package.json only pins the SDK.
    expect(stdout()).toContain("npm install @mastra/core");
  });

  it("rejects an unknown framework and writes nothing", async () => {
    expect(await cmdInit(args({ name: "X", framework: "bogus", dir: "x" }))).toBe(1);
    expect(stdout()).toContain("unknown framework 'bogus'");
    expect(existsSync(join(tmp, "x"))).toBe(false);
  });

  it("escapes user text into valid JS string literals", async () => {
    expect(
      await cmdInit(
        args({
          name: 'Bob"s "Agent"',
          description: "line1\nline2 \\ backslash",
          capabilities: 'say "hi"',
          framework: "custom",
          dir: "x",
        }),
      ),
    ).toBe(0);
    const entry = read("x", ENTRY);
    expect(entry).toContain('name: "Bob\\"s \\"Agent\\""');
    expect(entry).toContain('description: "line1\\nline2 \\\\ backslash"');
    expect(entry).toContain('id: "say \\"hi\\""');
    expect(() => execFileSync(process.execPath, ["--check", join(tmp, "x", ENTRY)])).not.toThrow();
  });
});

// --- the deprecated --provider alias -----------------------------------------

describe("--provider (deprecated)", () => {
  it("maps claude to anthropic and prints one deprecation line", async () => {
    expect(await cmdInit(args({ name: "X", provider: "claude", dir: "x" }))).toBe(0);
    expect(read("x", ENTRY)).toContain("ANTHROPIC_API_KEY");
    expect(stdout().match(/--provider is deprecated/g)).toHaveLength(1);
    expect(stdout()).toContain("--framework anthropic");
  });

  it("produces the same file as the framework it aliases", async () => {
    expect(await cmdInit(args({ name: "X", provider: "openai", dir: "a" }))).toBe(0);
    expect(await cmdInit(args({ name: "X", framework: "openai", dir: "b" }))).toBe(0);
    expect(read("a", ENTRY)).toBe(read("b", ENTRY));
  });

  it("accepts a provider in any case", async () => {
    expect(await cmdInit(args({ name: "X", provider: "Claude", dir: "x" }))).toBe(0);
    expect(read("x", ENTRY)).toContain("ANTHROPIC_API_KEY");
  });

  it("rejects an unknown provider", async () => {
    expect(await cmdInit(args({ name: "X", provider: "bogus", dir: "x" }))).toBe(1);
    expect(stdout()).toContain("unknown provider");
    expect(existsSync(join(tmp, "x"))).toBe(false);
  });

  it("covers exactly the old provider choices", () => {
    expect(PROVIDER_ALIASES).toEqual({ claude: "anthropic", openai: "openai", custom: "custom" });
  });
});

// --- package.json (the Node-specific contract) -------------------------------

describe("package.json", () => {
  it('sets "type": "module" and depends on gjallar-sdk', async () => {
    expect(await cmdInit(args({ name: "Bella Italia", framework: "custom", dir: "b" }))).toBe(0);
    const pkg = JSON.parse(read("b", "package.json")) as Record<string, unknown>;
    expect(pkg["type"]).toBe("module");
    expect(pkg["name"]).toBe("bella-italia");
    expect(pkg["main"]).toBe(ENTRY);
    expect((pkg["scripts"] as Record<string, string>)["start"]).toBe(`node ${ENTRY}`);
    expect((pkg["dependencies"] as Record<string, string>)["gjallar-sdk"]).toBe(
      SDK_DEPENDENCY_RANGE,
    );
  });

  it("omits a TODO description instead of echoing it", async () => {
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "x" }))).toBe(0);
    const pkg = JSON.parse(read("x", "package.json")) as Record<string, unknown>;
    expect(pkg["description"]).toBeUndefined();
  });

  it("names an --out entry in main and start", async () => {
    const out = "deploy/agent.js";
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "b", out }))).toBe(0);
    expect(existsSync(join(tmp, "b", out))).toBe(true);
    const pkg = JSON.parse(read("b", "package.json")) as Record<string, unknown>;
    expect(pkg["main"]).toBe(out);
    expect((pkg["scripts"] as Record<string, string>)["start"]).toBe(`node ${out}`);
  });

  it("folds into an existing package.json without clobbering it", () => {
    const existing = JSON.stringify({ name: "mine", version: "2.0.0", dependencies: { ky: "^1" } });
    const merged = mergePackageJson(existing, "js");
    expect(merged.content).not.toBeNull();
    const pkg = JSON.parse(merged.content as string) as Record<string, unknown>;
    expect(pkg["name"]).toBe("mine");
    expect(pkg["version"]).toBe("2.0.0");
    // A manifest that omits "type" is left alone: adding "type": "module"
    // would reinterpret the repository's existing .js files as ESM. The entry
    // is written as .mjs instead, which loads as ESM either way.
    expect(pkg["type"]).toBeUndefined();
    const deps = pkg["dependencies"] as Record<string, string>;
    expect(deps["ky"]).toBe("^1");
    expect(deps["gjallar-sdk"]).toBe(SDK_DEPENDENCY_RANGE);
    // One warning now: a manifest without "type" is left as CommonJS on
    // purpose (adding "module" would break its existing .js files), so the
    // operator is told why the entry is .mjs.
    expect(merged.warnings).toHaveLength(1);
    expect(merged.warnings[0]).toContain('declares no "type"');
  });

  it("warns instead of flipping an explicit commonjs package", () => {
    const merged = mergePackageJson(JSON.stringify({ type: "commonjs" }), "js");
    expect(JSON.parse(merged.content as string)["type"]).toBe("commonjs");
    expect(merged.warnings.join(" ")).toContain("ESM-only");
  });

  // The CommonJS warnings explain the extension the entry got, so they name
  // the project's own pair — never the other language's.
  it.each([
    ["js", /\.mjs\b/, /\.js\b/, /\.m?ts\b/],
    ["ts", /\.mts\b/, /\.ts\b/, /\.m?js\b/],
  ] as const)("names the %s extensions when the package is CommonJS", (lang, written, plain, other) => {
    for (const manifest of [{ name: "x" }, { name: "x", type: "commonjs" }]) {
      const text = mergePackageJson(JSON.stringify(manifest), lang).warnings.join(" ");
      expect(text).toMatch(written);
      expect(text).toMatch(plain);
      expect(text).not.toMatch(other);
    }
  });

  it("writes an .mjs entry into a commonjs project", async () => {
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "legacy", type: "commonjs" }));
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(existsSync(join(tmp, "gjallar_deploy.mjs"))).toBe(true);
    expect(existsSync(join(tmp, ENTRY))).toBe(false);
    expect(read("Dockerfile")).toContain('CMD ["node", "gjallar_deploy.mjs"]');
  });

  it("writes an .mts entry into a commonjs TypeScript project", async () => {
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "legacy", type: "commonjs" }));
    writeFileSync(join(tmp, "tsconfig.json"), "{}");
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(existsSync(join(tmp, "gjallar_deploy.mts"))).toBe(true);
    expect(existsSync(join(tmp, "gjallar_deploy.ts"))).toBe(false);
    expect(read("Dockerfile")).toContain('CMD ["npx", "tsx", "gjallar_deploy.mts"]');
  });

  it("keeps an existing gjallar-sdk pin and says so", () => {
    const merged = mergePackageJson(
      JSON.stringify({ type: "module", dependencies: { "gjallar-sdk": "0.1.0" } }),
      "js",
    );
    expect(merged.content).toBeNull();
    expect(merged.warnings.join(" ")).toContain("already pins gjallar-sdk@0.1.0");
  });

  it("leaves unparsable package.json alone", () => {
    const merged = mergePackageJson("{ not json", "js");
    expect(merged.content).toBeNull();
    expect(merged.warnings.join(" ")).toContain("not valid JSON");
  });

  // Read as the .gitignore is (below): Node's "utf8" decoding would write a
  // Latin-1 "José" back as "Jos�". npm reads package.json as UTF-8 too,
  // so the warning says to re-save it first. pip leaves a requirements.txt
  // that is not UTF-8 the same way (tests/test_cli.py).
  const notUtf8Manifest = [
    ["Latin-1", Buffer.from('{"name":"app","type":"module","author":"José"}', "latin1")],
    [
      "UTF-16 with a BOM",
      Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from('{"name":"app"}', "utf16le")]),
    ],
  ] as const;

  it.each(notUtf8Manifest)("leaves a %s one byte-identical and writes the rest", async (_, bytes) => {
    writeFileSync(join(tmp, "package.json"), bytes);
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(readFileSync(join(tmp, "package.json")).equals(bytes)).toBe(true);
    expect(stdout()).toContain("  kept   package.json  (already present, left untouched)\n");
    expect(readdirSync(tmp).some((file) => file.startsWith("gjallar_deploy."))).toBe(true);
    for (const file of [".gitignore", "Dockerfile", ".env.example"]) {
      expect(existsSync(join(tmp, file))).toBe(true);
    }
  });

  it.each(notUtf8Manifest)("says once what to add to a %s one", async (_, bytes) => {
    writeFileSync(join(tmp, "package.json"), bytes);
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(stdoutLines.filter((line) => line.startsWith("  ⚠ "))).toEqual([
      "  ⚠ package.json is not UTF-8, so init left it as it is — npm reads it as " +
        `UTF-8 too: re-save it as UTF-8, then add "gjallar-sdk": "${SDK_DEPENDENCY_RANGE}" ` +
        "to its dependencies.\n",
    ]);
  });

  it("merges rather than overwrites when scaffolding into --dir .", async () => {
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "keepme" }));
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "." }))).toBe(0);
    const pkg = JSON.parse(read("package.json")) as Record<string, unknown>;
    expect(pkg["name"]).toBe("keepme");
    expect(pkg["type"]).toBeUndefined();
    expect((pkg["dependencies"] as Record<string, string>)["gjallar-sdk"]).toBe(
      SDK_DEPENDENCY_RANGE,
    );
  });
});

// --- .gitignore --------------------------------------------------------------

describe(".gitignore", () => {
  it("ignores node_modules in a fresh scaffold", async () => {
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "x" }))).toBe(0);
    expect(read("x", ".gitignore")).toContain("node_modules/");
  });

  it("appends only the missing entries to an existing file", () => {
    expect(mergeGitignore("dist\n")).toBe("dist\nnode_modules/\n.env\n");
    expect(mergeGitignore("node_modules\n.env\n")).toBeNull();
    expect(mergeGitignore("dist")).toBe("dist\nnode_modules/\n.env\n");
    expect(mergeGitignore(null)).toBe("node_modules/\n.env\n");
  });

  it("does not clobber an operator's .gitignore", async () => {
    writeFileSync(join(tmp, ".gitignore"), "secrets/\n");
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    const gitignore = read(".gitignore");
    expect(gitignore).toContain("secrets/");
    expect(gitignore).toContain("node_modules/");
  });

  it("warns when an existing .gitignore cannot be read, since .env is then not added", async () => {
    // Reading a directory fails (EISDIR) wherever the tests run, root or not.
    // pip never reads a .gitignore, so it has nothing to warn about
    // (DESIGN.md, Accepted deviations).
    mkdirSync(join(tmp, ".gitignore"));
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    // Right under the file it is about, as pip prints its warnings.
    expect(stdout()).toContain(
      "  kept   .gitignore  (already present, left untouched)\n  ⚠ could not read .gitignore (EISDIR",
    );
    expect(stdout()).toContain("add node_modules/ and .env to it by hand, so .env stays out of git.");
  });

  // Node's "utf8" decoding swaps every byte it cannot read for U+FFFD, so
  // writing the text back would rewrite the operator's own lines, and ASCII
  // appended to UTF-16 (as Windows PowerShell 5.1 saves a file) is garbage.
  // pip never reads a .gitignore, but leaves the requirements.txt it adds to
  // the same way when that is not UTF-8 (tests/test_cli.py).
  const notUtf8 = [
    ["Latin-1", Buffer.from("# café\ndist/\n", "latin1")],
    ["UTF-16 with a BOM", Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from("dist/\n", "utf16le")])],
  ] as const;

  it.each(notUtf8)("leaves a %s one byte-identical and writes the rest", async (_, bytes) => {
    writeFileSync(join(tmp, ".gitignore"), bytes);
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(readFileSync(join(tmp, ".gitignore")).equals(bytes)).toBe(true);
    expect(stdout()).toContain("  kept   .gitignore  (already present, left untouched)\n");
    for (const file of [ENTRY, "package.json", "Dockerfile", ".env.example"]) {
      expect(existsSync(join(tmp, file))).toBe(true);
    }
  });

  it.each(notUtf8)("says once what to add to a %s one", async (_, bytes) => {
    writeFileSync(join(tmp, ".gitignore"), bytes);
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(stdoutLines.filter((line) => line.startsWith("  ⚠ "))).toEqual([
      "  ⚠ .gitignore is not UTF-8, so init left it as it is — " +
        "add node_modules/ and .env to it by hand, so .env stays out of git.\n",
    ]);
  });

  it("keeps the byte-order mark of a UTF-8 one it appends to", async () => {
    // A strict TextDecoder drops a leading BOM unless told to keep it, and
    // the append must change nothing before the end of the file.
    const bytes = Buffer.from("﻿# café\ndist/\n", "utf8");
    writeFileSync(join(tmp, ".gitignore"), bytes);
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(readFileSync(join(tmp, ".gitignore"))).toEqual(
      Buffer.concat([bytes, Buffer.from("node_modules/\n.env\n", "utf8")]),
    );
  });
});

// --- what each file's line says ----------------------------------------------

describe("reporting", () => {
  it("names the package.json and .gitignore it wrote", async () => {
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(stdout()).toContain("  wrote  package.json\n");
    expect(stdout()).toContain("  wrote  .gitignore\n");
  });

  it("reports a package.json it merged into as updated", async () => {
    // pip says `updated` for the requirements.txt it adds to
    // (tests/test_cli.py).
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "keepme" }));
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(stdout()).toContain("  updated package.json\n");
    expect(stdout()).not.toContain("kept   package.json");
  });

  it("reports a .gitignore it appended to as updated", async () => {
    writeFileSync(join(tmp, ".gitignore"), "secrets/\n");
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(stdout()).toContain("  updated .gitignore\n");
  });

  it("keeps a package.json and .gitignore that already have everything", async () => {
    const run = (): Promise<number> => cmdInit(args({ name: "X", framework: "custom" }));
    expect(await run()).toBe(0);
    stdoutLines = [];
    expect(await run()).toBe(0);
    expect(stdout()).toContain("  kept   package.json  (already present, left untouched)\n");
    expect(stdout()).toContain("  kept   .gitignore  (already present, left untouched)\n");
    expect(stdout()).not.toContain("updated");
  });

  it("does not promise an existing project is unchanged", async () => {
    // The package.json that marks the project is the one init merges into.
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "keepme" }));
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(stdout()).toContain("existing Node project detected");
    expect(stdout()).not.toContain("Existing files are kept.");
    expect(stdout()).toContain(
      "  Gjallar files next to it. Each line below says what happened to one file.\n",
    );
  });
});

// --- a write that fails ------------------------------------------------------

describe("a failed write", () => {
  it("is named, with the files above it in place, and exits 1", async () => {
    // A full disk fails the write itself, and that error names no file. The
    // prefix matches `Dockerfile.tmp` too, so a write that goes through a
    // sibling `.tmp` fails the same way. pip prints the same lines
    // (tests/test_cli.py).
    const dockerfile = join(tmp, "Dockerfile");
    const actual = await vi.importActual<typeof import("node:fs")>("node:fs");
    vi.mocked(writeFileSync).mockImplementation((file, data, options) => {
      if (String(file).startsWith(dockerfile)) {
        throw systemError("ENOSPC", "no space left on device", "write");
      }
      actual.writeFileSync(file, data, options);
    });
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(1);
    expect(stdout()).toContain(`  wrote  ${ENTRY}\n`);
    expect(stdout()).toContain("  error: could not write Dockerfile: No space left on device\n");
    expect(stdout()).toContain(
      "  every file listed above is in place; running the same command again writes the rest.\n",
    );
    expect(stdout()).not.toContain("next:");
  });

  it("is named within the target path", async () => {
    // pip: tests/test_init_messages.py.
    const dockerfile = join(tmp, "x", "Dockerfile");
    const actual = await vi.importActual<typeof import("node:fs")>("node:fs");
    vi.mocked(writeFileSync).mockImplementation((file, data, options) => {
      if (String(file).startsWith(dockerfile)) {
        throw systemError("ENOSPC", "no space left on device", "write");
      }
      actual.writeFileSync(file, data, options);
    });
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "x" }))).toBe(1);
    expect(stdout()).toContain("  error: could not write x/Dockerfile: No space left on device\n");
  });
});

// --- target-directory rules --------------------------------------------------

describe("target directory rules", () => {
  it("scaffolds into the cwd when it is empty and no --dir was passed", async () => {
    expect(await cmdInit(args({ name: "My Agent", framework: "custom" }))).toBe(0);
    expect(existsSync(join(tmp, ENTRY))).toBe(true);
    expect(existsSync(join(tmp, "package.json"))).toBe(true);
    expect(existsSync(join(tmp, "my-agent"))).toBe(false);
    expect(stdout()).toContain("scaffolded into current directory");
  });

  it("ignores hidden files when deciding the cwd is empty", async () => {
    mkdirSync(join(tmp, ".git"));
    writeFileSync(join(tmp, ".gitignore"), "dist/\n");
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    expect(existsSync(join(tmp, ENTRY))).toBe(true);
    expect(existsSync(join(tmp, ".git"))).toBe(true);
  });

  it("scaffolds into the cwd even when it holds unrelated files", async () => {
    // Behaviour change: init used to drop into a `<slug>/` subdirectory when
    // the cwd was non-empty but not a recognised project. Python never did
    // that, and it put the scaffold somewhere an operator wrapping their own
    // agent would not look. --force-new is now the only way to get a subdir.
    writeFileSync(join(tmp, "notes.txt"), "not ours\n");
    expect(await cmdInit(args({ name: "New Agent", framework: "custom" }))).toBe(0);
    expect(existsSync(join(tmp, ENTRY))).toBe(true);
    expect(existsSync(join(tmp, "new-agent", ENTRY))).toBe(false);
    expect(read("notes.txt")).toBe("not ours\n");
  });

  it("adds to a non-empty --dir target without touching what is there", async () => {
    // Until the two scaffolders were unified this was a refusal ("exists and
    // is not empty"). init is additive now: the operator's files stay, ours
    // arrive.
    mkdirSync(join(tmp, "x"));
    writeFileSync(join(tmp, "x", "existing.txt"), "do not overwrite");
    expect(await cmdInit(args({ name: "X", framework: "anthropic", dir: "x" }))).toBe(0);
    expect(read("x", "existing.txt")).toBe("do not overwrite");
    expect(existsSync(join(tmp, "x", ENTRY))).toBe(true);
  });

  it("accepts an existing target that only holds dotfiles", async () => {
    mkdirSync(join(tmp, "x"));
    writeFileSync(join(tmp, "x", ".keep"), "");
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "x" }))).toBe(0);
    expect(existsSync(join(tmp, "x", ENTRY))).toBe(true);
  });

  it("never overwrites a file that is already there", async () => {
    writeFileSync(join(tmp, ENTRY), "// mine\n");
    expect(await cmdInit(args({ name: "X", framework: "custom", dir: "." }))).toBe(0);
    expect(read(ENTRY)).toBe("// mine\n");
    expect(stdout()).toContain(`  kept   ${ENTRY}  (already present, left untouched)\n`);
  });

  it("is idempotent: a second run changes nothing and exits 0", async () => {
    const run = (): Promise<number> =>
      cmdInit(args({ name: "Twice", description: "d", framework: "openai" }));
    expect(await run()).toBe(0);
    const files = [ENTRY, "package.json", "Dockerfile", ".env.example", ".gitignore"];
    const before = files.map((f) => read(f));
    stdoutLines = [];
    expect(await run()).toBe(0);
    expect(files.map((f) => read(f))).toEqual(before);
    expect(stdout()).not.toMatch(/^ {2}(wrote|updated) /m);
  });
});

// --- --force -----------------------------------------------------------------

describe("--force", () => {
  it("reports a new entry file as wrote and an overwritten one as replaced", async () => {
    // pip's two words: they tell the operator whether --force took a file of
    // theirs.
    const run = (): Promise<number> =>
      cmdInit(args({ name: "X", framework: "custom", force: true }));
    expect(await run()).toBe(0);
    expect(stdout()).toContain(`wrote  ${ENTRY}`);
    expect(stdout()).not.toContain(`replaced ${ENTRY}`);
    stdoutLines = [];
    expect(await run()).toBe(0);
    expect(stdout()).toContain(`replaced ${ENTRY}`);
    expect(stdout()).not.toContain(`wrote  ${ENTRY}`);
  });

  it("leaves the old entry file whole when the overwrite dies mid-write", async () => {
    // Killed, or out of disk, before the new file lands: the operator must
    // still have the agent they had. Only the rename onto the entry file
    // fails, so an earlier write failing cannot make this pass.
    const entry = join(tmp, ENTRY);
    writeFileSync(entry, "// mine\n");
    const actual = await vi.importActual<typeof import("node:fs")>("node:fs");
    vi.mocked(renameSync).mockImplementation((from, to) => {
      if (to === entry) throw systemError("EINTR", "interrupted system call", "rename");
      actual.renameSync(from, to);
    });
    expect(await cmdInit(args({ name: "X", framework: "custom", force: true }))).toBe(1);
    expect(read(ENTRY)).toBe("// mine\n");
    expect(stdout()).not.toContain(`replaced ${ENTRY}`);
    expect(stdout()).toContain(`  error: could not write ${ENTRY}: Interrupted system call\n`);
  });
});

// --- a write that dies before it lands ----------------------------------------

describe("a write that dies before it lands", () => {
  // init rewrites package.json and .gitignore in place without --force, so
  // each goes in with one rename: stopped before it, the operator still has
  // exactly what they had. pip locks the same for requirements.txt
  // (tests/test_cli.py).
  const run = (): Promise<number> => cmdInit(args({ name: "X", framework: "custom" }));

  it("leaves the operator's package.json exactly as it was", async () => {
    const original = JSON.stringify({ name: "mine", version: "2.0.0" });
    writeFileSync(join(tmp, "package.json"), original);
    await failRenameOnto("package.json");
    await expect(run()).rejects.toThrow("simulated kill");
    expect(read("package.json")).toBe(original);
  });

  it("leaves no package.json rather than part of a new one", async () => {
    await failRenameOnto("package.json");
    await expect(run()).rejects.toThrow("simulated kill");
    expect(existsSync(join(tmp, "package.json"))).toBe(false);
  });

  it("leaves no Dockerfile rather than part of a new one", async () => {
    // A Dockerfile cut short would be kept by every later run ("already
    // present, left untouched"), so re-running would never repair it. With
    // none there, the next run writes one.
    await failRenameOnto("Dockerfile");
    await expect(run()).rejects.toThrow("simulated kill");
    expect(existsSync(join(tmp, "Dockerfile"))).toBe(false);
  });

  it("leaves the operator's .gitignore exactly as it was", async () => {
    writeFileSync(join(tmp, ".gitignore"), "dist/\n");
    await failRenameOnto(".gitignore");
    await expect(run()).rejects.toThrow("simulated kill");
    expect(read(".gitignore")).toBe("dist/\n");
  });

  it("leaves no .tmp behind in the operator's project", async () => {
    // Nothing of ours to find, delete, or commit by mistake. (A kill can
    // still leave one; the next rewrite replaces it.)
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "mine" }));
    await failRenameOnto("package.json");
    await expect(run()).rejects.toThrow("simulated kill");
    expect(readdirSync(tmp, { recursive: true }).filter((f) => f.endsWith(".tmp"))).toEqual([]);
  });

  it.each([
    ["refreshing an older copy", "---\nname: gjallar-agent\ndescription: an older copy\n---\n"],
    ["writing the first copy", null],
  ])("leaves the skill as it was when %s", async (_when, before) => {
    // The skill is instructions a coding agent follows, and a copy cut short
    // inside its first line no longer reads as ours, so no later run would
    // refresh it. What was there (an older copy, or nothing) is what is left.
    const skill = skillPath(tmp, "claude");
    if (before !== null) {
      mkdirSync(dirname(skill), { recursive: true });
      writeFileSync(skill, before);
    }
    await failRenameOnto("SKILL.md");
    await expect(run()).rejects.toThrow("simulated kill");
    expect(existsSync(skill) ? readFileSync(skill, "utf8") : null).toBe(before);
  });
});

// --- rewriting a file the operator has ----------------------------------------

describe("rewriting a file the operator has", () => {
  // The rename replaces a whole file, so on its own it would drop what a plain
  // write kept. pip locks the same for requirements.txt (tests/test_cli.py).
  const run = (): Promise<number> => cmdInit(args({ name: "X", framework: "custom" }));

  it("writes through a symlinked package.json and keeps the link", async () => {
    // Renaming onto the link itself would turn it into a regular file and
    // leave the manifest it points at without the dependency.
    mkdirSync(join(tmp, "config"));
    writeFileSync(join(tmp, "config", "package.json"), JSON.stringify({ name: "mine" }));
    symlinkSync(join("config", "package.json"), join(tmp, "package.json"));
    expect(await run()).toBe(0);
    expect(lstatSync(join(tmp, "package.json")).isSymbolicLink()).toBe(true);
    expect(read("config", "package.json")).toContain("gjallar-sdk");
  });

  it("writes through a link to an entry file that is not there yet", async () => {
    // `gjallar_deploy.js -> agent/deploy.js` before agent/deploy.js exists: a
    // plain write creates agent/deploy.js and keeps the link, so the rename
    // must too, not put a regular file where the link was.
    mkdirSync(join(tmp, "agent"));
    symlinkSync(join("agent", "deploy.js"), join(tmp, ENTRY));
    expect(await run()).toBe(0);
    expect(lstatSync(join(tmp, ENTRY)).isSymbolicLink()).toBe(true);
    expect(read("agent", "deploy.js")).toContain("defineAgent");
  });

  it("fails on a link loop as a plain write does", async () => {
    // `gjallar_deploy.js -> loop -> gjallar_deploy.js`: a plain write fails
    // with ELOOP and leaves both links alone. pip locks the same
    // (tests/test_cli.py).
    symlinkSync("loop", join(tmp, ENTRY));
    symlinkSync(ENTRY, join(tmp, "loop"));
    expect(await run()).toBe(1);
    expect(stdout()).toContain("Too many symbolic links encountered");
    expect(lstatSync(join(tmp, ENTRY)).isSymbolicLink()).toBe(true);
  });

  it("keeps package.json's permission bits", async () => {
    // A renamed-in file gets the umask's mode, not the operator's, so theirs
    // is copied across. 0o750 carries execute bits a freshly created file
    // never has: only the copy can explain it surviving.
    const path = join(tmp, "package.json");
    writeFileSync(path, JSON.stringify({ name: "mine" }));
    chmodSync(path, 0o750);
    expect(await run()).toBe(0);
    expect(read("package.json")).toContain("gjallar-sdk");
    expect(statSync(path).mode & 0o777).toBe(0o750);
  });

  it("--force keeps the entry file's permission bits", async () => {
    // --force replaces the entry file's text, not its mode: an operator who
    // made it executable keeps the bit.
    const path = join(tmp, ENTRY);
    writeFileSync(path, "// mine\n");
    chmodSync(path, 0o750);
    expect(await cmdInit(args({ name: "X", framework: "custom", force: true }))).toBe(0);
    expect(read(ENTRY)).not.toBe("// mine\n");
    expect(statSync(path).mode & 0o777).toBe(0o750);
  });

  // Root writes read-only files anyway.
  it.skipIf(process.getuid?.() === 0)(
    "refuses a package.json the operator made read-only",
    async () => {
      // A plain write refuses it, and the rename must not route around that:
      // renaming over a file needs only the directory's permission, not the
      // file's. So the file stays exactly as it was.
      const path = join(tmp, "package.json");
      const original = JSON.stringify({ name: "mine" });
      writeFileSync(path, original);
      chmodSync(path, 0o444);
      // The error a plain write gets: the file is opened for writing first.
      // Reported under the file's own name, not the .tmp beside it.
      expect(await run()).toBe(1);
      expect(stdout()).toContain("could not write package.json: Permission denied");
      expect(read("package.json")).toBe(original);
    },
  );

  it.skipIf(process.platform !== "darwin")(
    "refuses an immutable package.json with a plain write's error",
    async () => {
      // `chflags uchg` keeps writable mode bits, yet a plain write fails with
      // EPERM, not EACCES. pip locks the same (tests/test_cli.py).
      const path = join(tmp, "package.json");
      const original = JSON.stringify({ name: "mine" });
      writeFileSync(path, original);
      execFileSync("chflags", ["uchg", path]);
      try {
        expect(await run()).toBe(1);
        expect(stdout()).toContain("could not write package.json: Operation not permitted");
        expect(read("package.json")).toBe(original);
      } finally {
        execFileSync("chflags", ["nouchg", path]);
      }
    },
  );
});

// --- encoding ----------------------------------------------------------------

describe("the entry file's encoding", () => {
  it("is UTF-8 whatever the platform's code page", async () => {
    // writeFileSync encodes a string as UTF-8 on every platform. pip has to
    // ask for UTF-8 explicitly, or a Windows code page writes the operator's
    // text as bytes Python rejects; this pins that npm is never handed another
    // encoding. pip: test_cmd_init_entry_file_is_utf8_whatever_the_locale.
    const name = "Café — 客服";
    expect(await cmdInit(args({ name, framework: "custom" }))).toBe(0);
    const raw = readFileSync(join(tmp, ENTRY));
    expect(raw.includes(Buffer.from(name, "utf8"))).toBe(true);
    expect(() => new TextDecoder("utf-8", { fatal: true }).decode(raw)).not.toThrow();
  });

  it("carries a non-ASCII --out into the Dockerfile as UTF-8", async () => {
    // The Dockerfile's CMD names the entry file; Docker reads it as UTF-8.
    // pip: test_write_if_absent_writes_utf8_whatever_the_locale.
    expect(await cmdInit(args({ name: "X", framework: "custom", out: "服.js" }))).toBe(0);
    expect(readFileSync(join(tmp, "Dockerfile")).includes(Buffer.from("服.js", "utf8"))).toBe(true);
  });
});

// --- existing-project detection ----------------------------------------------

describe("detectExistingProject", () => {
  it("flags a package.json that names a package or declares deps", () => {
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "app" }));
    expect(detectExistingProject(tmp)).toBe("package.json with dependencies");
  });

  it("flags a package.json whose bytes are not all UTF-8", () => {
    // Read as UTF-8 with bad bytes replaced, as pip reads pyproject.toml and
    // requirements.txt: neither answer depends on them, and a strict decode
    // would stop init before it wrote anything. pip:
    // test_cmd_init_reads_an_existing_project_whatever_the_locale.
    writeFileSync(join(tmp, "package.json"), Buffer.from('{"name":"app","author":"José"}', "latin1"));
    expect(detectExistingProject(tmp)).toBe("package.json with dependencies");
  });

  it("flags a top-level JS/TS source file", () => {
    writeFileSync(join(tmp, "server.ts"), "export {};\n");
    expect(detectExistingProject(tmp)).toBe("JavaScript source (server.ts)");
  });

  it("ignores an empty package.json and unrelated files", () => {
    writeFileSync(join(tmp, "package.json"), "{}");
    writeFileSync(join(tmp, "notes.txt"), "hi");
    expect(detectExistingProject(tmp)).toBeNull();
  });

  it("ignores dotfiles and a missing directory", () => {
    writeFileSync(join(tmp, ".eslintrc.js"), "module.exports = {};\n");
    expect(detectExistingProject(tmp)).toBeNull();
    expect(detectExistingProject(join(tmp, "nope"))).toBeNull();
  });

  it("scaffolds in place inside an existing project", async () => {
    // Until the two scaffolders were unified this redirected to a second
    // command and exited 1. Now the entry file lands next to the operator's
    // code and the missing project files are filled in around it.
    writeFileSync(join(tmp, "index.js"), "console.log(1);\n");
    expect(await cmdInit(args({ name: "X", framework: "custom" }))).toBe(0);
    // pip's shape: tests/test_cli.py
    // test_cmd_init_in_an_existing_project_adds_alongside_instead_of_refusing.
    expect(stdout()).toContain(
      "  existing Node project detected: JavaScript source (index.js) — adding the\n",
    );
    expect(stdout()).toContain("Each line below says what happened to one file.");
    expect(existsSync(join(tmp, "x"))).toBe(false);
    expect(read("index.js")).toBe("console.log(1);\n");
    // The manifest is created first (declaring ESM), so the entry is `.js`.
    expect(existsSync(join(tmp, ENTRY))).toBe(true);
    expect((JSON.parse(read("package.json")) as Record<string, unknown>)["type"]).toBe("module");
    expect(existsSync(join(tmp, "Dockerfile"))).toBe(true);
  });

  it.each([
    { label: "--dir", flags: { dir: "proj" } },
    { label: "--force-new", flags: { forceNew: true } },
  ] as const)("announces an existing project that $label names", async ({ flags }) => {
    // It looked only at the current directory, where pip looks at whichever
    // directory init writes into. pip:
    // test_cmd_init_announces_an_existing_project_whatever_names_the_target.
    mkdirSync(join(tmp, "proj"));
    writeFileSync(join(tmp, "proj", "index.js"), "console.log(1);\n");
    expect(await cmdInit(args({ name: "Proj", framework: "custom", ...flags }))).toBe(0);
    expect(stdout()).toContain(
      "  existing Node project detected: JavaScript source (index.js) — adding the\n",
    );
  });

  it("detects the project's framework instead of asking", async () => {
    writeFileSync(
      join(tmp, "package.json"),
      JSON.stringify({ name: "shop-bot", type: "module", dependencies: { "@mastra/core": "^1" } }),
    );
    // `noPrompt` is in force: detection must settle the framework by itself.
    expect(await cmdInit(args({ name: "Shop Bot" }))).toBe(0);
    expect(stdout()).toContain("detected: mastra");
    expect(stdout()).toContain("gjallar init --framework");
    expect(read(ENTRY)).toContain("await myAgent.generate(message)");
    const pkg = JSON.parse(read("package.json")) as Record<string, unknown>;
    expect(pkg["name"]).toBe("shop-bot");
    expect((pkg["dependencies"] as Record<string, string>)["@mastra/core"]).toBe("^1");
    expect((pkg["dependencies"] as Record<string, string>)["gjallar-sdk"]).toBe(SDK_DEPENDENCY_RANGE);
  });

  it("does not mistake an `openai` dependency for a framework", async () => {
    writeFileSync(
      join(tmp, "package.json"),
      JSON.stringify({ name: "x", type: "module", dependencies: { openai: "^4", "@mastra/core": "^1" } }),
    );
    expect(await cmdInit(args({ name: "X" }))).toBe(0);
    expect(stdout()).not.toContain("multiple frameworks detected");
    expect(stdout()).toContain("detected: mastra");
  });

  it("scaffolds into a slug subdir under --force-new", async () => {
    writeFileSync(join(tmp, "index.js"), "console.log(1);\n");
    expect(await cmdInit(args({ name: "New Agent", framework: "custom", forceNew: true }))).toBe(0);
    expect(existsSync(join(tmp, "new-agent", ENTRY))).toBe(true);
    expect(existsSync(join(tmp, ENTRY))).toBe(false);
    expect(read("index.js")).toBe("console.log(1);\n");
  });
});

describe("looksEmpty", () => {
  it("treats dotfiles and missing directories as empty", () => {
    expect(looksEmpty(join(tmp, "nope"))).toBe(true);
    expect(looksEmpty(tmp)).toBe(true);
    writeFileSync(join(tmp, ".env"), "");
    expect(looksEmpty(tmp)).toBe(true);
    writeFileSync(join(tmp, "real.txt"), "");
    expect(looksEmpty(tmp)).toBe(false);
  });
});

// --- metadata placeholders ---------------------------------------------------

describe("metadata", () => {
  it("ships TODO placeholders when no metadata flags are passed", async () => {
    expect(await cmdInit(args({ name: "My Agent", framework: "anthropic", dir: "my-agent" }))).toBe(0);
    const entry = read("my-agent", ENTRY);
    expect(entry).toContain('description: "TODO:');
    expect(entry).toContain('industry: "TODO:');
    // Capabilities carry no TODO of their own: the renderer promotes a
    // placeholder Action (Python: tests/test_cli.py pins the same).
    expect(entry).toContain('id: "your_capability_id"');
    expect(entry).toContain('description: "TODO: what your_capability_id does');
    expect(entry).not.toMatch(/id: "TODO:/);
  });

  it("honors explicit flags over the placeholders", async () => {
    expect(
      await cmdInit(
        args({
          name: "Acme",
          description: "Italian restaurant",
          capabilities: " reservations , menu , ",
          industry: "restaurant",
          framework: "anthropic",
          dir: "acme",
        }),
      ),
    ).toBe(0);
    const entry = read("acme", ENTRY);
    expect(entry).toContain('industry: "restaurant"');
    expect(entry).toContain('description: "Italian restaurant"');
    expect(entry).toContain('id: "reservations"');
    expect(entry).toContain('"menu"');
    expect(entry).not.toContain("TODO: describe");
    expect(entry).not.toContain('industry: "TODO:');
  });

  it("falls back to the placeholder when --capabilities is all separators", async () => {
    expect(
      await cmdInit(args({ name: "X", capabilities: " , , ", framework: "custom", dir: "x" })),
    ).toBe(0);
    // The renderer's `your_capability_id` Action — not a capability TODO.
    expect(read("x", ENTRY)).toContain('id: "your_capability_id"');
    expect(read("x", ENTRY)).not.toMatch(/id: "TODO:/);
  });

  it("only prompts for name and framework, defaulting to anthropic", async () => {
    const asked: string[] = [];
    const prompt: PromptFn = async (message, defaultValue) => {
      asked.push(message);
      return defaultValue;
    };
    expect(await cmdInit(args({ prompt, dir: "any-agent" }))).toBe(0);
    expect(asked).toEqual(["Name", "Framework (anthropic/custom/openai)"]);
    const entry = read("any-agent", ENTRY);
    expect(entry).toContain('name: "My Agent"');
    expect(entry).toContain("ANTHROPIC_API_KEY");
  });

  it("exits 130 with scripting guidance when no answer can be read", async () => {
    // The default prompt, reading an input that has ended.
    const code = await cmdInit({ cwd: tmp, dir: "x", input: Readable.from([]) });
    expect(code).toBe(130);
    expect(stdout()).toContain("could not read an answer");
    expect(stdout()).toContain("--name");
    expect(stdout()).toContain("--framework");
    expect(existsSync(join(tmp, "x"))).toBe(false);
  });
});

// --- project-file templates --------------------------------------------------

describe("templates", () => {
  it("name the entry file and its run command in package.json", () => {
    const js = JSON.parse(
      packageJson({ slug: "a", description: "d", entryFile: "gjallar_deploy.js", lang: "js" }),
    ) as Record<string, unknown>;
    expect(js["main"]).toBe("gjallar_deploy.js");
    expect((js["scripts"] as Record<string, string>)["start"]).toBe("node gjallar_deploy.js");
    const ts = JSON.parse(
      packageJson({ slug: "a", description: "d", entryFile: "gjallar_deploy.ts", lang: "ts" }),
    ) as Record<string, unknown>;
    expect((ts["scripts"] as Record<string, string>)["start"]).toBe("npx tsx gjallar_deploy.ts");
  });

  it("run the entry file from the Dockerfile CMD", () => {
    expect(dockerfile("js", "gjallar_deploy.js")).toContain('CMD ["node", "gjallar_deploy.js"]');
    expect(dockerfile("js", "gjallar_deploy.mjs")).toContain('CMD ["node", "gjallar_deploy.mjs"]');
    expect(dockerfile("ts", "gjallar_deploy.ts")).toContain('CMD ["npx", "tsx", "gjallar_deploy.ts"]');
    expect(dockerfile("ts", "gjallar_deploy.mts")).toContain('CMD ["npx", "tsx", "gjallar_deploy.mts"]');
  });

  it("list GJALLAR_PUBLIC_URL and only the chosen provider key in .env.example", () => {
    const withKey = envExample("js", "OPENAI_API_KEY", "gjallar_deploy.js");
    expect(withKey).toMatch(/(^|\n)#[^\n]+\nGJALLAR_PUBLIC_URL=\n/);
    expect(withKey).toContain("OPENAI_API_KEY=");
    expect(withKey).not.toContain("ANTHROPIC_API_KEY");
    const withoutKey = envExample("js", null, "gjallar_deploy.js");
    expect(withoutKey).toContain("GJALLAR_PUBLIC_URL=");
    expect(withoutKey).not.toContain("API_KEY");
  });

  it("load .env in .env.example with the runner the entry's language needs", () => {
    // The flag sits before the file: after it, it would reach the agent as argv.
    expect(envExample("js", null, "gjallar_deploy.js")).toContain("`node --env-file=.env gjallar_deploy.js`");
    expect(envExample("js", null, "gjallar_deploy.mjs")).toContain("`node --env-file=.env gjallar_deploy.mjs`");
    expect(envExample("ts", null, "gjallar_deploy.ts")).toContain("`npx tsx --env-file=.env gjallar_deploy.ts`");
    expect(envExample("ts", null, "gjallar_deploy.mts")).toContain("`npx tsx --env-file=.env gjallar_deploy.mts`");
  });

});
