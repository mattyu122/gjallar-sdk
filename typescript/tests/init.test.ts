/**
 * `gjallar init` tests — mirrors the Python suite's init section in
 * `../tests/test_cli.py` (slug + scaffold shape, target-directory rules,
 * refuse-to-clobber, TODO placeholders, provider validation), plus the
 * Node-specific contracts: `"type": "module"` in package.json and a
 * node_modules `.gitignore` entry.
 *
 * Hermetic: every case runs inside a fresh `os.tmpdir()` directory passed via
 * `cwd`, and prompts are injected — the real HOME, cwd, and stdin are never
 * touched.
 */

import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { cmdInit, detectExistingProject, looksEmpty } from "../src/commands/init.js";
import type { InitArgs, PromptFn } from "../src/commands/init.js";
import {
  SDK_DEPENDENCY_RANGE,
  mainJs,
  mergeGitignore,
  mergePackageJson,
  readme,
  slugify,
} from "../src/templates.js";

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

const args = (overrides: Partial<InitArgs> = {}): InitArgs => ({
  cwd: tmp,
  prompt: noPrompt,
  ...overrides,
});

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
  it("writes a claude scaffold into --dir", async () => {
    const code = await cmdInit(
      args({
        name: "Bella Italia",
        description: "Italian restaurant",
        capabilities: "reservations,menu",
        provider: "claude",
        dir: "bella-italia",
      }),
    );
    expect(code).toBe(0);

    const main = read("bella-italia", "main.js");
    expect(main).toContain('import { serve } from "gjallar-sdk";');
    expect(main).toContain('name: "Bella Italia"');
    expect(main).toContain('capabilities: ["reservations", "menu"]');
    expect(main).toContain("ANTHROPIC_API_KEY");
    expect(main).toContain("https://api.anthropic.com/v1/messages");
    // `Probe` was removed from the package in 0.20.0. The scaffold must not
    // name it in an import: ESM resolves named imports at link time, so a
    // stale `Probe` here crashes `node main.js` before the handler ever runs.
    expect(main).not.toContain("Probe");
    expect(main).not.toContain("new Action({");
    expect(main).not.toContain("--probes");

    for (const f of ["package.json", ".gitignore", "Dockerfile", ".env.example", "README.md"]) {
      expect(existsSync(join(tmp, "bella-italia", f)), `missing ${f}`).toBe(true);
    }
    // Regression guard (Python 0.8.0a4): no host-specific configs by default.
    expect(existsSync(join(tmp, "bella-italia", "fly.toml"))).toBe(false);
    expect(existsSync(join(tmp, "bella-italia", "requirements.txt"))).toBe(false);
  });

  it("emits Node commands, never Python ones", async () => {
    expect(await cmdInit(args({ name: "X", provider: "custom", dir: "x" }))).toBe(0);
    const files = [
      read("x", "main.js"),
      read("x", "README.md"),
      read("x", "Dockerfile"),
      stdout(),
    ].join("\n");
    expect(files).not.toMatch(/pip install|python main\.py|requirements\.txt/);
    expect(read("x", "Dockerfile")).toContain('CMD ["node", "main.js"]');
    expect(read("x", "README.md")).toContain("npm install");
    expect(stdout()).toContain("npm install");
    expect(stdout()).toContain("node main.js");
    expect(stdout()).toContain("gjallar verify http://localhost:8080");
  });

  it("uses the openai template when asked", async () => {
    expect(await cmdInit(args({ name: "X", provider: "openai", dir: "x" }))).toBe(0);
    const main = read("x", "main.js");
    expect(main).toContain("OPENAI_API_KEY");
    expect(main).toContain("/chat/completions");
    expect(stdout()).toContain("export OPENAI_API_KEY=...");
  });

  // Parity with Python's test_cmd_init_marks_the_system_prompt_as_a_todo.
  // The scaffold promises that any value starting with "TODO:" still needs
  // the operator's attention. The system prompt shapes every single response,
  // so shipping it as a finished-looking "You are X." made it the one field
  // that promise did not cover.
  it.each(["claude", "openai"])(
    "marks the %s scaffold's system prompt as a TODO",
    async (provider) => {
      expect(await cmdInit(args({ name: "Bella", provider, dir: "x" }))).toBe(0);
      const main = read("x", "main.js");
      expect(main).toContain(
        'const SYSTEM = "TODO: You are Bella. Add 2-3 sentences',
      );
    },
  );

  it("ships an echo handler stub for the custom provider", async () => {
    expect(await cmdInit(args({ name: "X", provider: "custom", dir: "x" }))).toBe(0);
    const main = read("x", "main.js");
    expect(main).toContain("async function handler(message)");
    expect(main).toContain("TODO: replace with your agent logic");
    expect(main).not.toContain("API_KEY");
  });

  it("rejects an unknown provider", async () => {
    expect(await cmdInit(args({ name: "X", provider: "bogus", dir: "x" }))).toBe(1);
    expect(stdout()).toContain("unknown provider");
    expect(existsSync(join(tmp, "x"))).toBe(false);
  });

  it("accepts a provider in any case", async () => {
    expect(await cmdInit(args({ name: "X", provider: "Claude", dir: "x" }))).toBe(0);
    expect(read("x", "main.js")).toContain("ANTHROPIC_API_KEY");
  });
});

// --- package.json (the Node-specific contract) -------------------------------

describe("package.json", () => {
  it('sets "type": "module" and depends on gjallar-sdk', async () => {
    expect(await cmdInit(args({ name: "Bella Italia", provider: "custom", dir: "b" }))).toBe(0);
    const pkg = JSON.parse(read("b", "package.json")) as Record<string, unknown>;
    expect(pkg["type"]).toBe("module");
    expect(pkg["name"]).toBe("bella-italia");
    expect(pkg["main"]).toBe("main.js");
    expect((pkg["scripts"] as Record<string, string>)["start"]).toBe("node main.js");
    expect((pkg["dependencies"] as Record<string, string>)["gjallar-sdk"]).toBe(
      SDK_DEPENDENCY_RANGE,
    );
  });

  it("omits a TODO description instead of echoing it", async () => {
    expect(await cmdInit(args({ name: "X", provider: "custom", dir: "x" }))).toBe(0);
    const pkg = JSON.parse(read("x", "package.json")) as Record<string, unknown>;
    expect(pkg["description"]).toBeUndefined();
  });

  it("folds into an existing package.json without clobbering it", () => {
    const existing = JSON.stringify({ name: "mine", version: "2.0.0", dependencies: { ky: "^1" } });
    const merged = mergePackageJson(existing);
    expect(merged.content).not.toBeNull();
    const pkg = JSON.parse(merged.content as string) as Record<string, unknown>;
    expect(pkg["name"]).toBe("mine");
    expect(pkg["version"]).toBe("2.0.0");
    expect(pkg["type"]).toBe("module");
    const deps = pkg["dependencies"] as Record<string, string>;
    expect(deps["ky"]).toBe("^1");
    expect(deps["gjallar-sdk"]).toBe(SDK_DEPENDENCY_RANGE);
    expect(merged.warnings).toEqual([]);
  });

  it("warns instead of flipping an explicit commonjs package", () => {
    const merged = mergePackageJson(JSON.stringify({ type: "commonjs" }));
    expect(JSON.parse(merged.content as string)["type"]).toBe("commonjs");
    expect(merged.warnings.join(" ")).toContain("ESM-only");
  });

  it("keeps an existing gjallar-sdk pin and says so", () => {
    const merged = mergePackageJson(
      JSON.stringify({ type: "module", dependencies: { "gjallar-sdk": "0.1.0" } }),
    );
    expect(merged.content).toBeNull();
    expect(merged.warnings.join(" ")).toContain("already pins gjallar-sdk@0.1.0");
  });

  it("leaves unparsable package.json alone", () => {
    const merged = mergePackageJson("{ not json");
    expect(merged.content).toBeNull();
    expect(merged.warnings.join(" ")).toContain("not valid JSON");
  });

  it("merges rather than overwrites when scaffolding into --dir .", async () => {
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "keepme" }));
    expect(
      await cmdInit(args({ name: "X", provider: "custom", dir: ".", forceNew: true })),
    ).toBe(0);
    const pkg = JSON.parse(read("package.json")) as Record<string, unknown>;
    expect(pkg["name"]).toBe("keepme");
    expect(pkg["type"]).toBe("module");
    expect((pkg["dependencies"] as Record<string, string>)["gjallar-sdk"]).toBe(
      SDK_DEPENDENCY_RANGE,
    );
  });
});

// --- .gitignore --------------------------------------------------------------

describe(".gitignore", () => {
  it("ignores node_modules in a fresh scaffold", async () => {
    expect(await cmdInit(args({ name: "X", provider: "custom", dir: "x" }))).toBe(0);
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
    expect(await cmdInit(args({ name: "X", provider: "custom" }))).toBe(0);
    const gitignore = read(".gitignore");
    expect(gitignore).toContain("secrets/");
    expect(gitignore).toContain("node_modules/");
  });
});

// --- target-directory rules --------------------------------------------------

describe("target directory rules", () => {
  it("scaffolds into the cwd when it is empty and no --dir was passed", async () => {
    expect(await cmdInit(args({ name: "My Agent", provider: "custom" }))).toBe(0);
    expect(existsSync(join(tmp, "main.js"))).toBe(true);
    expect(existsSync(join(tmp, "package.json"))).toBe(true);
    expect(existsSync(join(tmp, "my-agent"))).toBe(false);
    expect(stdout()).toContain("scaffolded into current directory");
  });

  it("ignores hidden files when deciding the cwd is empty", async () => {
    mkdirSync(join(tmp, ".git"));
    writeFileSync(join(tmp, ".gitignore"), "dist/\n");
    expect(await cmdInit(args({ name: "X", provider: "custom" }))).toBe(0);
    expect(existsSync(join(tmp, "main.js"))).toBe(true);
    expect(existsSync(join(tmp, ".git"))).toBe(true);
  });

  it("falls back to a slug subdirectory when the cwd holds unrelated files", async () => {
    writeFileSync(join(tmp, "notes.txt"), "not ours\n");
    expect(await cmdInit(args({ name: "New Agent", provider: "custom" }))).toBe(0);
    expect(existsSync(join(tmp, "new-agent", "main.js"))).toBe(true);
    expect(read("notes.txt")).toBe("not ours\n");
    expect(stdout()).toContain("cd new-agent");
  });

  it("refuses to clobber a non-empty target directory", async () => {
    mkdirSync(join(tmp, "x"));
    writeFileSync(join(tmp, "x", "existing.txt"), "do not overwrite");
    expect(await cmdInit(args({ name: "X", provider: "claude", dir: "x" }))).toBe(1);
    expect(stdout()).toContain("not empty");
    expect(read("x", "existing.txt")).toBe("do not overwrite");
    expect(existsSync(join(tmp, "x", "main.js"))).toBe(false);
  });

  it("accepts an existing target that only holds dotfiles", async () => {
    mkdirSync(join(tmp, "x"));
    writeFileSync(join(tmp, "x", ".keep"), "");
    expect(await cmdInit(args({ name: "X", provider: "custom", dir: "x" }))).toBe(0);
    expect(existsSync(join(tmp, "x", "main.js"))).toBe(true);
  });

  it("never overwrites a file that is already there", async () => {
    writeFileSync(join(tmp, "main.js"), "// mine\n");
    writeFileSync(join(tmp, "README.md"), "# mine\n");
    expect(
      await cmdInit(args({ name: "X", provider: "custom", dir: ".", forceNew: true })),
    ).toBe(0);
    expect(read("main.js")).toBe("// mine\n");
    expect(read("README.md")).toBe("# mine\n");
    expect(stdout()).toContain("kept existing");
  });
});

// --- existing-project detection ----------------------------------------------

describe("detectExistingProject", () => {
  it("flags a package.json that names a package or declares deps", () => {
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "app" }));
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

  it("redirects init to `gjallar wrap` and writes nothing", async () => {
    writeFileSync(join(tmp, "index.js"), "console.log(1);\n");
    expect(await cmdInit(args({ name: "X", provider: "custom", dir: "x" }))).toBe(1);
    expect(stdout()).toContain("gjallar wrap");
    expect(stdout()).toContain("gjallar_deploy.js");
    expect(stdout()).toContain("--force-new");
    expect(existsSync(join(tmp, "x"))).toBe(false);
  });

  it("scaffolds into a slug subdir under --force-new", async () => {
    writeFileSync(join(tmp, "index.js"), "console.log(1);\n");
    expect(
      await cmdInit(args({ name: "New Agent", provider: "custom", forceNew: true })),
    ).toBe(0);
    expect(existsSync(join(tmp, "new-agent", "main.js"))).toBe(true);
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
    expect(await cmdInit(args({ name: "My Agent", provider: "claude", dir: "my-agent" }))).toBe(0);
    const main = read("my-agent", "main.js");
    expect(main).toContain('description: "TODO:');
    expect(main).toContain('industry: "TODO:');
    expect(main).toMatch(/capabilities: \["TODO:/);
    expect(read("my-agent", "README.md")).toContain("TODO");
  });

  it("honors explicit flags over the placeholders", async () => {
    expect(
      await cmdInit(
        args({
          name: "Acme",
          description: "Italian restaurant",
          capabilities: " reservations , menu , ",
          industry: "restaurant",
          provider: "claude",
          dir: "acme",
        }),
      ),
    ).toBe(0);
    const main = read("acme", "main.js");
    expect(main).toContain('industry: "restaurant"');
    expect(main).toContain('description: "Italian restaurant"');
    expect(main).toContain('capabilities: ["reservations", "menu"]');
    expect(main).not.toContain("TODO: describe");
  });

  it("falls back to the placeholder when --capabilities is all separators", async () => {
    expect(
      await cmdInit(args({ name: "X", capabilities: " , , ", provider: "custom", dir: "x" })),
    ).toBe(0);
    expect(read("x", "main.js")).toMatch(/capabilities: \["TODO:/);
  });

  it("only prompts for name and provider", async () => {
    const asked: string[] = [];
    const prompt: PromptFn = async (message, defaultValue) => {
      asked.push(message);
      return defaultValue;
    };
    expect(await cmdInit(args({ prompt, dir: "any-agent" }))).toBe(0);
    expect(asked).toEqual(["Name", "LLM (claude/openai/custom)"]);
    const main = read("any-agent", "main.js");
    expect(main).toContain('name: "My Agent"');
    expect(main).toContain("ANTHROPIC_API_KEY");
  });

  it("exits 130 with scripting guidance when there is no TTY", async () => {
    // vitest runs with a non-TTY stdin, so the default prompt path applies.
    const code = await cmdInit({ cwd: tmp, dir: "x" });
    expect(code).toBe(130);
    expect(stdout()).toContain("no interactive terminal");
    expect(stdout()).toContain("--name");
    expect(existsSync(join(tmp, "x"))).toBe(false);
  });
});

// --- template escaping -------------------------------------------------------

describe("templates", () => {
  it("escapes user text into valid JS string literals", () => {
    const main = mainJs({
      name: 'Bob"s "Agent"',
      description: "line1\nline2 \\ backslash",
      capabilities: ['say "hi"'],
      industry: "software / SaaS",
      provider: "custom",
    });
    expect(main).toContain('name: "Bob\\"s \\"Agent\\""');
    expect(main).toContain('description: "line1\\nline2 \\\\ backslash"');
    expect(main).toContain('capabilities: ["say \\"hi\\""]');
  });

  it("renders a TODO description as an explicit invitation in the README", () => {
    const withTodo = readme("Acme", "TODO: describe what your agent solves", "claude");
    expect(withTodo).toContain("_TODO: describe what Acme solves.");
    expect(withTodo).toContain("export ANTHROPIC_API_KEY=...");
    expect(withTodo).toContain("docker build -t acme .");

    const real = readme("Acme", "Real description", "custom");
    expect(real).toContain("Real description");
    expect(real).not.toContain("export ");
    expect(real).toContain("docker run -p 8080:8080 -e YOUR_KEY=...");
  });
});
