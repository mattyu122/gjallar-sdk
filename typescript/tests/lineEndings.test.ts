/**
 * Line endings of the files `gjallar init` and `gjallar skill install` write,
 * and of the operator's files they add to — mirrors the Python suite's
 * `tests/test_line_endings.py`.
 *
 * Node writes a string as given on every platform, and pip does too, so the
 * same files land byte for byte. Reading is the other half: git checks files
 * out with CRLF on Windows (`core.autocrlf`, Git for Windows' default),
 * whichever SDK wrote them.
 */

import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { atomicWrite } from "../src/atomic-write.js";
import { cmdInit } from "../src/commands/init.js";
import type { PromptFn } from "../src/commands/init.js";
import { installSkill, skillPath, skillText } from "../src/commands/skill.js";
import { mergeGitignore } from "../src/templates.js";

const OLDER_COPY = "---\nname: gjallar-agent\ndescription: an older copy\n---\n";

let tmp: string;

beforeEach(() => {
  tmp = mkdtempSync(join(tmpdir(), "gjallar-eol-"));
  vi.spyOn(process.stdout, "write").mockImplementation((() => true) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  rmSync(tmp, { recursive: true, force: true });
});

const noPrompt: PromptFn = async (message) => {
  throw new Error(`unexpected prompt: ${message}`);
};

const plantSkill = (content: Buffer): string => {
  const path = skillPath(tmp, "claude");
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, content);
  return path;
};

const outcomes = () => new Map(installSkill(tmp).map((w) => [w.path, w.outcome]));

describe("what init and skill install write", () => {
  it("atomicWrite writes the text as given", () => {
    const path = join(tmp, "f.txt");
    atomicWrite(path, "a\nb\r\nc");
    expect(readFileSync(path)).toEqual(Buffer.from("a\nb\r\nc"));
  });

  it("init writes every file with LF", async () => {
    const rc = await cmdInit({
      name: "Eol Agent",
      description: "d",
      capabilities: "a",
      industry: "i",
      framework: "custom",
      cwd: tmp,
      prompt: noPrompt,
    });
    expect(rc).toBe(0);
    const written = (readdirSync(tmp, { recursive: true }) as string[])
      .map((f) => join(tmp, f))
      .filter((f) => statSync(f).isFile());
    expect(written).toContain(skillPath(tmp, "claude"));
    expect(written.filter((f) => readFileSync(f).includes("\r\n"))).toEqual([]);
  });
});

describe("a copy of the skill in other line endings", () => {
  // Python reads it as text, which turns "\r\n" and a lone "\r" into "\n".
  it.each([
    ["CRLF", "\r\n"],
    ["CR", "\r"],
  ])("in %s is ours and unchanged, left as it is", (_name, eol) => {
    const content = Buffer.from(skillText().split("\n").join(eol), "utf8");
    const planted = plantSkill(content);
    expect(outcomes().get(planted)).toBe("unchanged");
    expect(readFileSync(planted)).toEqual(content);
  });

  it("is refreshed in LF when it is an older copy", () => {
    const planted = plantSkill(Buffer.from(OLDER_COPY.split("\n").join("\r\n"), "utf8"));
    expect(outcomes().get(planted)).toBe("updated");
    expect(readFileSync(planted)).toEqual(Buffer.from(skillText(), "utf8"));
  });
});

describe("an operator's .gitignore", () => {
  // pip adds to a requirements.txt the same way (tests/test_line_endings.py).
  it("gains its missing lines in its own line ending", () => {
    expect(mergeGitignore("dist\r\n")).toBe("dist\r\nnode_modules/\r\n.env\r\n");
    expect(mergeGitignore("dist\r\nbuild")).toBe("dist\r\nbuild\r\nnode_modules/\r\n.env\r\n");
    expect(mergeGitignore("dist\n")).toBe("dist\nnode_modules/\n.env\n");
  });
});
