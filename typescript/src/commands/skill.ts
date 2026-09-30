/**
 * `gjallar skill` — the Gjallar skill for coding agents, and where it goes.
 *
 * Port of the Python SDK's `_skill_cmd.py`.
 *
 * A skill is a folder holding a `SKILL.md`: a frontmatter block that names
 * it and says when it applies, then the instructions. Claude Code reads
 * `.claude/skills/` in a project and `~/.claude/skills/` for the user; Codex
 * reads `.agents/skills/` and `~/.agents/skills/`. Both pick a skill up by
 * themselves when a request matches its `description` line, so a developer
 * who has this one installed can say "publish this agent on Gjallar" and
 * their coding agent knows the whole path — scaffold, card, missing details,
 * deploy, verify — without pasting anything.
 *
 * The text is the prompt https://gjallarai.com/docs hands out under "Hand it
 * to your coding agent". It ships inside the npm package under `skills/`
 * (listed in package.json `files`; a byte-identical copy of the repository's
 * `skills/`, the single source, pinned by tests in both languages), resolved
 * relative to this module the way `spec.ts` resolves the protocol spec:
 *
 *   <pkg>/src/commands/skill.ts  (tsx / vitest)  → ../../skills/…
 *   <pkg>/dist/commands/skill.js (published)     → ../../skills/…
 */

import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { atomicWrite } from "../atomic-write.js";
import { print } from "../cli-shared.js";
import { WriteFailed, reportWriteFailure, writing } from "../write-failure.js";

export const SKILL_NAME = "gjallar-agent";
export const SKILL_FILENAME = "SKILL.md";

export type SkillTarget = "claude" | "codex";
export const SKILL_TARGETS: readonly SkillTarget[] = ["claude", "codex"];
/** Where each coding agent looks, relative to a project root or to the home
 * directory — the same two paths in both places. */
export const SKILL_DIRS: Readonly<Record<SkillTarget, string>> = {
  claude: join(".claude", "skills"),
  codex: join(".agents", "skills"),
};

/** Every copy of this skill opens with this frontmatter. The installer
 * refreshes a file that starts this way — an earlier copy of ours — and
 * leaves any other file at the same path alone. */
const OURS = `---\nname: ${SKILL_NAME}\n`;

const HERE = dirname(fileURLToPath(import.meta.url));

/** Candidate locations for the bundled skill, in resolution order. */
export const SKILL_SEARCH_PATHS: readonly string[] = [
  resolve(HERE, "..", "..", "skills", SKILL_NAME, SKILL_FILENAME),
  // Defensive: a flattened build puts this module one level below the root.
  resolve(HERE, "..", "skills", SKILL_NAME, SKILL_FILENAME),
];

export class SkillNotBundled extends Error {}

export type SkillOutcome = "wrote" | "updated" | "unchanged" | "kept";

export interface SkillWrite {
  readonly path: string;
  readonly outcome: SkillOutcome;
}

/** The skill as bundled. Throws `SkillNotBundled` on a partial install. */
export function skillText(): string {
  for (const candidate of SKILL_SEARCH_PATHS) {
    if (existsSync(candidate)) return readFileSync(candidate, "utf8");
  }
  throw new SkillNotBundled(
    "this install carries no gjallar-agent skill; reinstall gjallar-sdk, or copy " +
      "the prompt from https://gjallarai.com/docs",
  );
}

export function skillPath(root: string, target: SkillTarget): string {
  return join(root, SKILL_DIRS[target], SKILL_NAME, SKILL_FILENAME);
}

/** Both writes go in with one rename: a copy cut short inside its first line
 * would no longer start with `OURS`, so no later run would refresh it.
 *
 * Read as Python reads text, `\r\n` and a lone `\r` as `\n`, so line endings
 * are not compared: git checks the skill out with CRLF on Windows
 * (`core.autocrlf`, Git for Windows' default), whichever SDK wrote it, and
 * that copy is ours and unchanged. */
function writeOne(path: string, text: string): SkillWrite {
  if (existsSync(path)) {
    const existing = readFileSync(path, "utf8").replace(/\r\n?/g, "\n");
    if (!existing.startsWith(OURS)) return { path, outcome: "kept" };
    if (existing === text) return { path, outcome: "unchanged" };
    atomicWrite(path, text);
    return { path, outcome: "updated" };
  }
  mkdirSync(dirname(path), { recursive: true });
  atomicWrite(path, text);
  return { path, outcome: "wrote" };
}

/** A skill file as its line names it: relative to `root` when inside it. */
const shownPath = (path: string, root: string): string => relative(root, path) || path;

/**
 * Write the skill under `root` for each target, saying what happened to each
 * file.
 *
 * `onWrite` hears about each file as soon as it is written, so a caller that
 * prints from it has reported every write that landed before one fails. A
 * failure throws `WriteFailed` naming the file as `describeSkillWrite` would.
 */
export function installSkill(
  root: string,
  targets: readonly SkillTarget[] = SKILL_TARGETS,
  onWrite: (write: SkillWrite) => void = () => {},
): SkillWrite[] {
  const text = skillText();
  return targets.map((target) => {
    const path = skillPath(root, target);
    const write = writing(shownPath(path, root), () => writeOne(path, text));
    onWrite(write);
    return write;
  });
}

/** One line per file, in the voice of `gjallar init`. */
export function describeSkillWrite(write: SkillWrite, root: string): string {
  const shown = shownPath(write.path, root);
  if (write.outcome === "kept") return `  kept      ${shown}  (not this skill — left untouched)`;
  return `  ${write.outcome.padEnd(9)} ${shown}`;
}

export interface SkillArgs {
  action: "install" | "show";
  global?: boolean;
  dir?: string | null;
  only?: SkillTarget | null;
  /** Test seam: the directory `--dir` is resolved against. */
  cwd?: string;
  /** Test seam: what `--global` means. */
  home?: string;
}

export async function cmdSkill(args: SkillArgs): Promise<number> {
  try {
    if (args.action === "show") {
      print(skillText());
      return 0;
    }
    return cmdInstall(args);
  } catch (exc) {
    if (exc instanceof SkillNotBundled) {
      print(`  error: ${exc.message}`);
      return 1;
    }
    if (exc instanceof WriteFailed) return reportWriteFailure(exc);
    throw exc;
  }
}

function cmdInstall(args: SkillArgs): number {
  const root = args.global === true
    ? (args.home ?? homedir())
    : resolve(args.cwd ?? process.cwd(), args.dir ?? ".");
  const targets: readonly SkillTarget[] = args.only ? [args.only] : SKILL_TARGETS;
  const where = args.global === true ? "your home directory" : root;
  print(`\n  gjallar skill — ${SKILL_NAME} for Claude Code and Codex, in ${where}\n`);
  installSkill(root, targets, (write) => print(describeSkillWrite(write, root)));
  print(
    "\n  From now on, asking Claude Code or Codex to put an agent on Gjallar " +
      "loads it. `gjallar skill show` prints it for any other tool.\n",
  );
  return 0;
}
