/**
 * `gjallar skill` and the skill `gjallar init` writes — mirrors the Python
 * suite's `tests/test_skill.py`.
 *
 * Pinned: the bundled text is the repository's single source (this package's
 * `skills/` copy equals `../skills/`), the installer writes both coding
 * agents' directories, refreshes only its own earlier copy, and `init` writes
 * it alongside the project files. Hermetic: fresh temp directories, injected
 * home, stdout captured.
 */

import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { main } from "../src/cli.js";
import { cmdInit } from "../src/commands/init.js";
import type { PromptFn } from "../src/commands/init.js";
import {
  SKILL_DIRS,
  SKILL_NAME,
  cmdSkill,
  installSkill,
  skillPath,
  skillText,
} from "../src/commands/skill.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = resolve(HERE, "..", "..", "skills", SKILL_NAME, "SKILL.md");
const NPM_COPY = resolve(HERE, "..", "skills", SKILL_NAME, "SKILL.md");

let tmp: string;
let out: string[];

beforeEach(() => {
  tmp = mkdtempSync(join(tmpdir(), "gjallar-skill-"));
  out = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    out.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  rmSync(tmp, { recursive: true, force: true });
});

const noPrompt: PromptFn = async (message) => {
  throw new Error(`unexpected prompt: ${message}`);
};

describe("the bundled skill", () => {
  it("is the repository's single source, byte for byte", () => {
    expect(skillText()).toBe(readFileSync(NPM_COPY, "utf8"));
    expect(readFileSync(NPM_COPY, "utf8")).toBe(readFileSync(SOURCE, "utf8"));
  });

  it("names itself, says when it applies, and marks the prompt the site copies", () => {
    const text = skillText();
    expect(text.startsWith(`---\nname: ${SKILL_NAME}\ndescription: `)).toBe(true);
    expect(text.indexOf("<!-- prompt:start -->")).toBeGreaterThan(0);
    expect(text.indexOf("<!-- prompt:end -->")).toBeGreaterThan(text.indexOf("<!-- prompt:start -->"));
  });
});

describe("installSkill", () => {
  it("writes where Claude Code and Codex look", () => {
    const writes = installSkill(tmp);
    expect(writes.map((w) => w.outcome)).toEqual(["wrote", "wrote"]);
    expect(new Set(writes.map((w) => w.path))).toEqual(
      new Set([
        join(tmp, ".claude", "skills", SKILL_NAME, "SKILL.md"),
        join(tmp, ".agents", "skills", SKILL_NAME, "SKILL.md"),
      ]),
    );
    for (const w of writes) expect(readFileSync(w.path, "utf8")).toBe(skillText());
  });

  it("refreshes only its own earlier copy", () => {
    installSkill(tmp);
    expect(installSkill(tmp).map((w) => w.outcome)).toEqual(["unchanged", "unchanged"]);

    const stale = skillPath(tmp, "claude");
    writeFileSync(stale, skillText().replace("PHASE 6", "PHASE 5"));
    const foreign = skillPath(tmp, "codex");
    writeFileSync(foreign, "---\nname: someone-elses-skill\n---\n");

    const outcomes = new Map(installSkill(tmp).map((w) => [w.path, w.outcome]));
    expect(outcomes.get(stale)).toBe("updated");
    expect(readFileSync(stale, "utf8")).toBe(skillText());
    expect(outcomes.get(foreign)).toBe("kept");
    expect(readFileSync(foreign, "utf8").startsWith("---\nname: someone-elses-skill")).toBe(true);
  });
});

describe("a SKILL.md that is not UTF-8", () => {
  // Latin-1: a lone 0xe9 is not UTF-8. pip reads it the same way (tests/test_skill.py).
  const NOT_UTF8 = Buffer.from("notes caf\xe9\n", "latin1");
  const KEPT_CLAUDE =
    `  kept      ${join(".claude", "skills", SKILL_NAME, "SKILL.md")}  (not this skill — left untouched)\n`;

  const plant = (content: Buffer): string => {
    const path = skillPath(tmp, "claude");
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, content);
    return path;
  };

  it("is someone else's: skill install keeps it byte for byte", async () => {
    const planted = plant(NOT_UTF8);
    expect(await cmdSkill({ action: "install", dir: tmp })).toBe(0);
    expect(out.join("")).toContain(KEPT_CLAUDE);
    expect(readFileSync(planted)).toEqual(NOT_UTF8);
  });

  it("is someone else's: init keeps it byte for byte and succeeds", async () => {
    const planted = plant(NOT_UTF8);
    const rc = await cmdInit({
      name: "Skill Agent",
      description: "d",
      capabilities: "a",
      industry: "i",
      framework: "custom",
      cwd: tmp,
      prompt: noPrompt,
    });
    expect(rc).toBe(0);
    expect(out.join("")).toContain(KEPT_CLAUDE);
    expect(readFileSync(planted)).toEqual(NOT_UTF8);
  });

  it("is a damaged copy of ours when it opens with our frontmatter: refreshed", () => {
    const planted = plant(Buffer.concat([Buffer.from(skillText(), "utf8"), NOT_UTF8]));
    const outcomes = new Map(installSkill(tmp).map((w) => [w.path, w.outcome]));
    expect(outcomes.get(planted)).toBe("updated");
    expect(readFileSync(planted, "utf8")).toBe(skillText());
  });
});

describe("gjallar init", () => {
  it("writes the skill next to the project files", async () => {
    const rc = await cmdInit({
      name: "Skill Agent",
      description: "d",
      capabilities: "a",
      industry: "i",
      framework: "custom",
      provider: null,
      dir: null,
      out: null,
      forceNew: false,
      force: false,
      dryRun: false,
      cwd: tmp,
      prompt: noPrompt,
    });
    expect(rc).toBe(0);
    for (const sub of Object.values(SKILL_DIRS)) {
      expect(existsSync(join(tmp, sub, SKILL_NAME, "SKILL.md"))).toBe(true);
    }
    expect(out.join("")).toContain(`wrote     ${join(".claude", "skills", SKILL_NAME, "SKILL.md")}`);
  });

  it("reports the skill write that landed before one failed", async () => {
    writeFileSync(join(tmp, ".agents"), "not a directory\n");
    const rc = await cmdInit({
      name: "Skill Agent",
      description: "d",
      capabilities: "a",
      industry: "i",
      framework: "custom",
      cwd: tmp,
      prompt: noPrompt,
    });
    expect(rc).toBe(1);
    const text = out.join("");
    const wrote = text.indexOf(`  wrote     ${join(".claude", "skills", SKILL_NAME, "SKILL.md")}\n`);
    const failed = text.indexOf(
      `  error: could not write ${join(".agents", "skills", SKILL_NAME, "SKILL.md")}: Not a directory\n`,
    );
    expect(wrote).toBeGreaterThanOrEqual(0);
    expect(failed).toBeGreaterThan(wrote);
  });

  it("--dry-run names the skill and writes nothing", async () => {
    const rc = await cmdInit({
      name: "x",
      description: "d",
      capabilities: "a",
      industry: "i",
      framework: "custom",
      provider: null,
      dir: null,
      out: null,
      forceNew: false,
      force: false,
      dryRun: true,
      cwd: tmp,
      prompt: noPrompt,
    });
    expect(rc).toBe(0);
    expect(out.join("")).toContain("would write the gjallar-agent skill");
    expect(existsSync(join(tmp, ".claude"))).toBe(false);
    expect(existsSync(join(tmp, ".agents"))).toBe(false);
  });
});

describe("gjallar skill", () => {
  it("install --global writes the home directory", async () => {
    expect(await cmdSkill({ action: "install", global: true, home: tmp })).toBe(0);
    expect(out.join("")).toContain("your home directory");
    expect(existsSync(join(tmp, ".claude", "skills", SKILL_NAME, "SKILL.md"))).toBe(true);
    expect(existsSync(join(tmp, ".agents", "skills", SKILL_NAME, "SKILL.md"))).toBe(true);
  });

  it("install --only writes one target", async () => {
    expect(await main(["skill", "install", "--dir", tmp, "--only", "codex"])).toBe(0);
    expect(existsSync(join(tmp, ".agents", "skills", SKILL_NAME, "SKILL.md"))).toBe(true);
    expect(existsSync(join(tmp, ".claude"))).toBe(false);
  });

  it("install reports the write that landed before one failed", async () => {
    // A file sits where Codex's directory goes, so the second write fails.
    // pip prints the same (tests/test_skill.py).
    writeFileSync(join(tmp, ".agents"), "not a directory\n");
    expect(await cmdSkill({ action: "install", dir: tmp })).toBe(1);
    const text = out.join("");
    const wrote = text.indexOf(`  wrote     ${join(".claude", "skills", SKILL_NAME, "SKILL.md")}\n`);
    const failed = text.indexOf(
      `  error: could not write ${join(".agents", "skills", SKILL_NAME, "SKILL.md")}: Not a directory\n`,
    );
    expect(wrote).toBeGreaterThanOrEqual(0);
    expect(failed).toBeGreaterThan(wrote);
  });

  it("show prints the skill", async () => {
    expect(await main(["skill", "show"])).toBe(0);
    expect(out.join("").trim()).toBe(skillText().trim());
  });

  it("needs install or show, and a known --only", async () => {
    expect(await main(["skill"])).toBe(2);
    expect(await main(["skill", "bogus"])).toBe(2);
    expect(await main(["skill", "install", "--only", "cursor"])).toBe(2);
  });
});
