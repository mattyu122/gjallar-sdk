/**
 * The lines `gjallar init` prints, which pip prints the same.
 *
 * Mirrors `../tests/test_init_messages.py`, which pins them for pip, the
 * source of truth. The next steps name each ecosystem's own commands
 * (`npm install`, `node`) and the framework lists hold each SDK's own keys;
 * everything else here is one line in both SDKs. pip's `--help` check has no
 * counterpart: npm's usage text is its own (DESIGN.md, Accepted deviations).
 *
 * Hermetic: every case runs inside a fresh `os.tmpdir()` directory passed via
 * `cwd`; answers come from an injected prompt or an in-memory stream, never
 * the real stdin.
 */

import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, sep } from "node:path";
import { Readable } from "node:stream";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SUPPORTED_FRAMEWORKS } from "../src/adapters.js";
import { pathlibForm } from "../src/cli-shared.js";
import { main } from "../src/cli.js";
import { cmdInit } from "../src/commands/init.js";
import type { InitArgs, PromptFn } from "../src/commands/init.js";

const BANNER = "\n  gjallar init — scaffold an agent\n\n";
const ENTRY = "gjallar_deploy.js";

/** What init prints once a prompt reads no answer, after the newline that
 * ends the prompt's own line. */
const noInputHint = (framework: string): string =>
  "\n" +
  "  could not read an answer — pass the values as flags:\n" +
  `    gjallar init --name "My Agent" --framework ${framework}\n` +
  "\n";

let tmp: string;
let stdoutChunks: string[];

beforeEach(() => {
  tmp = mkdtempSync(join(tmpdir(), "gjallar-init-messages-"));
  stdoutChunks = [];
  vi.stubEnv("NO_COLOR", "1");
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    stdoutChunks.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  rmSync(tmp, { recursive: true, force: true });
});

const stdout = (): string => stdoutChunks.join("");

const noPrompt: PromptFn = async (message) => {
  throw new Error(`unexpected prompt: ${message}`);
};

const init = (overrides: Partial<InitArgs>): Promise<number> =>
  cmdInit({ cwd: tmp, prompt: noPrompt, ...overrides });

/** `init` answering its prompts from `piped`, as from a pipe. */
const initReading = (piped: string, overrides: Partial<InitArgs>): Promise<number> =>
  cmdInit({ cwd: tmp, input: Readable.from(piped ? [piped] : []), ...overrides });

// --- banner and the deprecated --provider ------------------------------------

describe("banner and --provider", () => {
  it("prints the banner", async () => {
    expect(await init({ name: "A", framework: "custom" })).toBe(0);
    expect(stdout().startsWith(BANNER)).toBe(true);
  });

  it("prints one deprecation warning for --provider", async () => {
    expect(await init({ name: "A", provider: "claude" })).toBe(0);
    expect(
      stdout().startsWith(
        BANNER +
          "  warning: --provider is deprecated and will be removed in the next " +
          "release; use --framework anthropic instead.\n",
      ),
    ).toBe(true);
  });

  it("reaches the alias in any case", async () => {
    expect(await init({ name: "A", provider: "CLAUDE" })).toBe(0);
    expect(readFileSync(join(tmp, ENTRY), "utf8")).toContain("ANTHROPIC_API_KEY");
    expect(stdout()).toContain("use --framework anthropic instead.");
  });

  it("names the aliases and the frameworks for an unknown provider", async () => {
    expect(await init({ name: "A", provider: "Bogus", dir: "x" })).toBe(1);
    const frameworks = [...SUPPORTED_FRAMEWORKS].sort().join("|");
    expect(stdout()).toBe(
      BANNER +
        "  error: unknown provider 'Bogus'. use claude, custom, openai — or, better, " +
        `--framework <${frameworks}>.\n`,
    );
    expect(readdirSync(tmp)).toEqual([]);
  });

  it("refuses --framework and --provider together", async () => {
    expect(await init({ name: "A", framework: "custom", provider: "claude" })).toBe(1);
    expect(stdout()).toBe(
      BANNER + "  error: pass --framework only; --provider is a deprecated alias for it.\n",
    );
    expect(readdirSync(tmp)).toEqual([]);
  });

  it("refuses an unknown framework before asking for the name", async () => {
    expect(await init({ framework: "bogus" })).toBe(1);
    expect(stdout()).toContain("  error: unknown framework 'bogus'.");
  });
});

describe("flags", () => {
  it("does not take --yes", async () => {
    // It was a flag of the `wrap` command merged into init in 0.23.0, and did
    // nothing there; pip refuses it too.
    const stderr: string[] = [];
    vi.spyOn(process.stderr, "write").mockImplementation(((chunk: unknown) => {
      stderr.push(String(chunk));
      return true;
    }) as typeof process.stderr.write);
    const target = join(tmp, "x");
    expect(await main(["init", "--name", "A", "--framework", "custom", "--dir", target, "--yes"])).toBe(2);
    expect(stderr.join("")).toContain("gjallar: error: unrecognized arguments: --yes");
    expect(readdirSync(tmp)).toEqual([]);
  });
});

// --- the framework prompt and the detection hint ------------------------------

describe("the framework prompt and the detection hint", () => {
  it("lists the choose-only keys sorted", async () => {
    const asked: string[] = [];
    const prompt: PromptFn = async (message, defaultValue) => {
      asked.push(message);
      return defaultValue;
    };
    expect(await init({ name: "A", prompt })).toBe(0);
    expect(asked).toEqual(["Framework (anthropic/custom/openai)"]);
  });

  it("refuses a provider alias", async () => {
    expect(await init({ name: "A", prompt: async () => "claude" })).toBe(1);
    expect(stdout()).toContain("  error: unknown framework 'claude'.");
    expect(existsSync(join(tmp, ENTRY))).toBe(false);
  });

  it("lists every framework sorted after a detection", async () => {
    writeFileSync(
      join(tmp, "package.json"),
      JSON.stringify({ name: "a", type: "module", dependencies: { "@mastra/core": "1" } }),
    );
    expect(await init({ name: "A" })).toBe(0);
    const frameworks = [...SUPPORTED_FRAMEWORKS].sort().join("|");
    expect(stdout()).toContain(
      `  detected: mastra\n  (override with: gjallar init --framework ${frameworks})\n`,
    );
  });
});

// --- a prompt with no answer to read ------------------------------------------

describe("a prompt with no answer to read", () => {
  it("reads piped answers", async () => {
    expect(await initReading("Piped Bot\ncustom\n", {})).toBe(0);
    expect(readFileSync(join(tmp, ENTRY), "utf8")).toContain('name: "Piped Bot"');
  });

  it("prints the hint at the name prompt", async () => {
    expect(await initReading("", { framework: "custom" })).toBe(130);
    expect(stdout()).toBe(BANNER + "  Name [My Agent]: \n" + noInputHint("custom"));
    expect(readdirSync(tmp)).toEqual([]);
  });

  it("prints the hint at the framework prompt", async () => {
    expect(await initReading("", { name: "A" })).toBe(130);
    expect(
      stdout().endsWith(
        "  Framework (anthropic/custom/openai) [anthropic]: \n" + noInputHint("anthropic"),
      ),
    ).toBe(true);
    expect(readdirSync(tmp)).toEqual([]);
  });
});

// --- the file lines -----------------------------------------------------------

const fileLines = (out: string): string[] =>
  out.split("\n").filter((line) => line.startsWith("  wrote ") || line.startsWith("  kept "));

describe("the file lines", () => {
  it("name the target directory", async () => {
    expect(await init({ name: "A", framework: "custom", dir: "./x//y/" })).toBe(0);
    expect(fileLines(stdout())).toEqual([
      // package.json first: its "type" decides the entry file's extension.
      "  wrote  x/y/package.json",
      `  wrote  x/y/${ENTRY}`,
      "  wrote  x/y/Dockerfile",
      "  wrote  x/y/.env.example",
      "  wrote  x/y/.gitignore",
      // The skill's lines are named within the target.
      "  wrote     .claude/skills/gjallar-agent/SKILL.md",
      "  wrote     .agents/skills/gjallar-agent/SKILL.md",
    ]);
    expect(stdout()).toContain("\n  scaffolded x/y/\n  next:\n    1. cd x/y\n");
  });

  it("name a kept entry file within the target path", async () => {
    expect(await init({ name: "A", framework: "custom", forceNew: true })).toBe(0);
    stdoutChunks = [];
    expect(await init({ name: "A", framework: "custom", forceNew: true })).toBe(0);
    expect(stdout()).toContain(
      `  kept   a/${ENTRY}  (already present, left untouched)\n` +
        "         pass --force to overwrite it, or --out to write elsewhere.\n",
    );
    // Each kept file says so on its own line, and nothing sums them up after.
    expect(stdout()).not.toContain("kept existing");
  });

  it("end the output with one blank line", async () => {
    expect(await init({ name: "A", framework: "custom" })).toBe(0);
    expect(
      stdout().endsWith("    6. npx gjallar publish <your https url> --email you@biz.com\n\n"),
    ).toBe(true);
    expect(stdout()).not.toContain("echo handler");
  });

  it("put a warning right under the file it is about", async () => {
    // pip: tests/test_init_messages.py, for a requirements.txt it cannot read.
    writeFileSync(join(tmp, "package.json"), JSON.stringify({ name: "keep" }));
    expect(await init({ name: "A", framework: "custom" })).toBe(0);
    expect(stdout()).toContain('  updated package.json\n  ⚠ package.json declares no "type"');
    expect(stdout()).not.toContain("  warning:");
  });
});

// --- how a directory is named -------------------------------------------------

describe("pathlibForm", () => {
  // The same table pins Python's own pathlib in tests/test_init_messages.py.
  it.runIf(sep === "/").each([
    ["", "."],
    [".", "."],
    ["./", "."],
    ["./x/", "x"],
    ["x//y", "x/y"],
    ["x/./y/", "x/y"],
    ["x/../y", "x/../y"],
    ["/abs/x/", "/abs/x"],
    ["/", "/"],
    ["//x", "//x"],
    ["///x", "/x"],
  ])("names %j as %j", (given, shown) => {
    expect(pathlibForm(given)).toBe(shown);
  });
});
