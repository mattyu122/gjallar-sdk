/**
 * `gjallar init` — scaffold an agent project.
 *
 * Port of the Python SDK's `_init_cmd.py`, translated to the Node ecosystem.
 *
 * `init` writes the entry file `gjallar_deploy.<ext>`,
 * rendered by `adapters.ts` from the same framework table, so the two are
 * byte-identical for the same framework and metadata. `init` differs only by
 * additionally writing, when absent, the project files around it —
 * `package.json` (merged, never overwritten), `.gitignore` (appended),
 * `Dockerfile` and `.env.example` — each naming the entry file that
 * was actually written.
 *
 * `init` is additive and idempotent: it never overwrites a file that exists,
 * so re-running it is a no-op that reports what it kept, and running it inside
 * an existing Node project drops the entry file in place (with framework
 * detection), then fills in the missing project
 * files. `--force-new` scaffolds into a fresh subdirectory instead.
 *
 * Public surface:
 *   - `looksEmpty(dir)`            — directory-emptiness check, ignores dotfiles
 *   - `detectExistingProject(dir)` — heuristic for "this is already a Node project"
 *   - `PROVIDER_ALIASES`           — the deprecated `--provider` → `--framework` map
 *   - `cmdInit(args)`              — main entry point (returns the exit code)
 */

import {
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  statSync,
} from "node:fs";
import { createInterface } from "node:readline";
import type { Interface } from "node:readline";
import { dirname, extname, join, resolve } from "node:path";

import { atomicWrite } from "../atomic-write.js";
import {
  ADAPTER_BASENAME,
  ADAPTER_TEMPLATES,
  CHOOSE_ONLY_FRAMEWORKS,
  SUPPORTED_FRAMEWORKS,
  renderAdapter,
} from "../adapters.js";
import type { FrameworkId } from "../adapters.js";
import { pathlibForm } from "../cli-shared.js";
import { warn } from "../term.js";
import {
  GITIGNORE_ENTRIES,
  SDK_DEPENDENCY_RANGE,
  SDK_PACKAGE_NAME,
  TODO_DESCRIPTION,
  TODO_INDUSTRY,
  dockerfile,
  entryRunCommand,
  envExample,
  mergeGitignore,
  mergePackageJson,
  packageJson,
  slugify,
} from "../templates.js";
import { SKILL_DIRS, SKILL_NAME, SKILL_TARGETS, describeSkillWrite, installSkill } from "./skill.js";
import { adapterExtension, inspectProject } from "../project-detection.js";
import type { ProjectLang, ProjectProfile } from "../project-detection.js";
import { installCommand, resolveFramework, validateFrameworkKey } from "./scaffold.js";
import { WriteFailed, reportWriteFailure, writing } from "../write-failure.js";

const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

/** Exit code Python's `_prompt` uses when it cannot read an answer (EOF/^C). */
const EXIT_NO_INPUT = 130;

/** Source extensions that mark a directory as "already a JS/TS project". */
const SOURCE_EXTENSIONS = new Set([".js", ".mjs", ".cjs", ".ts", ".mts", ".cts"]);

/**
 * The deprecated `--provider` values and the table key each one means. Kept
 * for one release so existing scripts keep working; `cmdInit` prints a
 * deprecation line when it is used.
 */
export const PROVIDER_ALIASES: Readonly<Record<string, FrameworkId>> = {
  claude: "anthropic",
  openai: "openai",
  custom: "custom",
};

/**
 * What `init` falls back to when nothing was asked for and nothing was
 * detected: the old default provider (`claude`), through the alias table.
 */
const DEFAULT_FRAMEWORK: FrameworkId = "anthropic";

/** Ask the operator for a value. Injectable so tests never touch stdin. */
export type PromptFn = (message: string, defaultValue: string) => Promise<string>;

export interface InitArgs {
  name?: string | null;
  description?: string | null;
  /** Comma-separated, mirroring Python's `--capabilities`. */
  capabilities?: string | null;
  industry?: string | null;
  /** `--framework` — any adapter table key. */
  framework?: string | null;
  /** `--provider` — deprecated alias for `--framework` (see `PROVIDER_ALIASES`). */
  provider?: string | null;
  /** Target directory (default: cwd, or the name's slug — see `resolveTarget`). */
  dir?: string | null;
  forceNew?: boolean;
  /** `--out` — entry file path (default: the adapter table's filename). */
  out?: string | null;
  /** `--force` — overwrite the entry file if it already exists. */
  force?: boolean;
  /** `--dry-run` — report what would be written, without writing it. */
  dryRun?: boolean;
  /** Base directory the command resolves against. Defaults to `process.cwd()`. */
  cwd?: string;
  /** Interactive prompt implementation. Defaults to a line of `input` per question. */
  prompt?: PromptFn;
  /** Where the default prompt reads its answers. Defaults to `process.stdin`. */
  input?: NodeJS.ReadableStream;
}

// ---------------------------------------------------------------------------
// Directory heuristics
// ---------------------------------------------------------------------------

/**
 * True if `dir` has no "real" contents.
 *
 * Hidden dotfiles (.git, .gitignore, .env, .DS_Store) don't count, so
 * `mkdir foo && cd foo && git init && gjallar init` drops the scaffold into
 * `./foo` instead of a nested `./foo/foo-agent/`.
 */
export function looksEmpty(dir: string): boolean {
  if (!existsSync(dir)) return true;
  let entries: string[];
  try {
    entries = readdirSync(dir);
  } catch {
    // Unreadable directory: treat as non-empty so we never scaffold blind.
    return false;
  }
  return entries.every((name) => name.startsWith("."));
}

/**
 * Return a short human-readable reason if `dir` already looks like a Node
 * project, else `null` — also for a `dir` that does not exist yet.
 *
 * `init` uses it to say out loud that it noticed existing code and is adding
 * files alongside it rather than starting a project, whichever directory it
 * writes into, as Python's `_detect_existing_project` does.
 * Deliberately conservative — only obvious signals, never a stray file:
 *
 *   - `package.json` naming a package or declaring dependencies
 *   - a top-level `.js`/`.mjs`/`.cjs`/`.ts` source file (Python: a `.py` file)
 */
export function detectExistingProject(dir: string): string | null {
  const pkgPath = join(dir, "package.json");
  if (existsSync(pkgPath)) {
    let content = "";
    try {
      content = readFileSync(pkgPath, "utf8");
    } catch {
      content = "";
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(content);
    } catch {
      parsed = null;
    }
    if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
      const pkg = parsed as Record<string, unknown>;
      if (
        pkg["dependencies"] !== undefined ||
        pkg["devDependencies"] !== undefined ||
        typeof pkg["name"] === "string"
      ) {
        return "package.json with dependencies";
      }
    }
  }

  let entries: string[];
  try {
    entries = readdirSync(dir);
  } catch {
    entries = [];
  }
  for (const entry of entries) {
    if (entry.startsWith(".")) continue;
    if (!SOURCE_EXTENSIONS.has(extname(entry))) continue;
    let isFile = false;
    try {
      isFile = statSync(join(dir, entry)).isFile();
    } catch {
      isFile = false;
    }
    if (isFile) return `JavaScript source (${entry})`;
  }

  return null;
}

interface Target {
  path: string;
  /** Named `.`: the directory the operator ran the command in. Compared by
   * name, as Python compares `Path(".")`, so `--dir "$PWD"` prints its path. */
  isCwd: boolean;
  /** What to print — `--dir` as pathlib prints it, or the slug. */
  display: string;
}

/**
 * Target directory rules, in order (identical to Python's):
 *
 *   1. `--dir` wins.
 *   2. `--force-new` starts a fresh subdirectory named after the agent's slug.
 *   3. otherwise the current directory, whatever it already holds.
 *
 * Rule 3 used to be conditional: a cwd that was neither empty nor a
 * recognised Node project got a `<slug>/` subdirectory. That put the scaffold
 * somewhere an operator wrapping their own agent would not look, and Python
 * never did it. The command is additive, so a non-empty directory is not a
 * reason to go somewhere else.
 */
function resolveTarget(args: InitArgs, baseDir: string, slug: string): Target {
  // Matches Python exactly: --dir wins, --force-new starts a fresh
  // subdirectory, everything else lands in the current directory whatever it
  // already contains. The command is additive, so "this directory has files
  // in it" is not a reason to go somewhere else — it used to silently drop
  // the scaffold into a slug subdirectory, which is not where an operator
  // wrapping their existing agent expects it.
  if (args.dir) {
    const display = pathlibForm(args.dir);
    return { path: resolve(baseDir, args.dir), isCwd: display === ".", display };
  }
  if (args.forceNew) {
    return { path: resolve(baseDir, slug), isCwd: false, display: slug };
  }
  return { path: baseDir, isCwd: true, display: "." };
}

/** `file` in `target` as pip names it (`x/Dockerfile`, or `Dockerfile` in
 * the current directory), in every line about that file. */
function shown(target: Target, file: string): string {
  return pathlibForm(`${target.display}/${file}`);
}

// ---------------------------------------------------------------------------
// Prompting
// ---------------------------------------------------------------------------

/** Raised when a prompt has no answer to read: its input ended, or ^C. */
class NoInputError extends Error {}

/**
 * The default prompt: one line of `input` per question, from a terminal or a
 * pipe, as Python's `input()` reads it. When there is none to read it ends
 * the prompt's line and throws `NoInputError`, where Python's `_prompt`
 * prints the same newline and exits 130.
 *
 * One reader serves every question, opened at the first, so a run that asks
 * nothing never touches stdin. A readline interface per question would read
 * ahead a piped answer meant for the next question and lose it on close.
 */
function linePrompt(input: NodeJS.ReadableStream): { prompt: PromptFn; close: () => void } {
  let reader: { rl: Interface; lines: AsyncIterator<string> } | null = null;
  let ended = false;
  const open = (): { rl: Interface; lines: AsyncIterator<string> } => {
    // Line editing only when both ends are a terminal, as with Python's input().
    const terminal = (input as { isTTY?: boolean }).isTTY === true && process.stdout.isTTY === true;
    const rl = createInterface({ input, output: process.stdout, terminal });
    rl.once("close", () => {
      ended = true;
    });
    return { rl, lines: rl[Symbol.asyncIterator]() };
  };
  const prompt: PromptFn = async (message, defaultValue) => {
    reader ??= open();
    const suffix = defaultValue ? ` [${defaultValue}]` : "";
    const text = `  ${message}${suffix}: `;
    // A closed interface refuses prompt(), yet answers piped before the end
    // of input are still waiting to be read.
    if (ended) {
      process.stdout.write(text);
    } else {
      reader.rl.setPrompt(text);
      reader.rl.prompt();
    }
    const next = await reader.lines.next();
    if (next.done === true) {
      print();
      throw new NoInputError();
    }
    return next.value.trim() || defaultValue;
  };
  return { prompt, close: () => reader?.rl.close() };
}

/**
 * What to pass instead, once a prompt has no answer to read: stdin at its end
 * (a script, CI) or ^C. `framework` is the one the operator already chose,
 * else the default. Python's `_print_no_input_hint`.
 */
function printNoInputHint(framework: string): void {
  print();
  print("  could not read an answer — pass the values as flags:");
  print(`    gjallar init --name "My Agent" --framework ${framework}`);
  print();
}

// ---------------------------------------------------------------------------
// Framework selection
// ---------------------------------------------------------------------------

/**
 * `--framework`, checked, or the deprecated `--provider` mapped through
 * `PROVIDER_ALIASES` (printing one deprecation line), or `null` when neither
 * was given. Checked before anything is asked or created, so a refused key
 * leaves nothing behind. Returns an exit code for a refused flag. Python's
 * `_resolve_explicit_framework`.
 */
function explicitFramework(args: InitArgs): FrameworkId | number | null {
  if (args.framework && args.provider) {
    print("  error: pass --framework only; --provider is a deprecated alias for it.");
    return 1;
  }
  if (args.framework) return validateFrameworkKey(args.framework);
  if (!args.provider) return null;
  const key = args.provider.toLowerCase();
  // An own-property check: a plain lookup would also match "constructor".
  if (!Object.prototype.hasOwnProperty.call(PROVIDER_ALIASES, key)) {
    print(
      `  error: unknown provider '${args.provider}'. use ` +
        `${Object.keys(PROVIDER_ALIASES).sort().join(", ")} — or, better, ` +
        `--framework <${[...SUPPORTED_FRAMEWORKS].sort().join("|")}>.`,
    );
    return 1;
  }
  const alias = PROVIDER_ALIASES[key] as FrameworkId;
  print(
    `  warning: --provider is deprecated and will be removed in the next ` +
      `release; use --framework ${alias} instead.`,
  );
  return alias;
}

/**
 * Ask which framework to scaffold when nothing was requested or detected.
 * Only the choose-only keys are offered — by the time we get here detection
 * has found no framework, so those are the realistic answers — but any table
 * key is accepted.
 */
async function promptFramework(prompt: PromptFn): Promise<FrameworkId | number> {
  const choices = [...CHOOSE_ONLY_FRAMEWORKS].sort().join("/");
  return validateFrameworkKey(await prompt(`Framework (${choices})`, DEFAULT_FRAMEWORK));
}

// ---------------------------------------------------------------------------
// File emission
// ---------------------------------------------------------------------------

/** One emitted file and what happened to it (for the operator-facing log). */
type WriteOutcome = "written" | "skipped" | "updated";

/** What happened to a file `init` may add to, and anything the operator must do by hand. */
interface Emitted {
  outcome: WriteOutcome;
  warnings: readonly string[];
}

/**
 * Write `content` to `path` unless a file is already there.
 *
 * Python writes unconditionally because its target directory is always empty.
 * Ours can hold the operator's own files — an existing project, a re-run —
 * and clobbering their `README.md` (or, worse, their entry file) there is
 * not a scaffolding step, it's data loss.
 *
 * With one rename, like every write here: a file cut short would exist, so
 * every later run would keep it and none would repair it.
 */
function writeIfAbsent(path: string, content: string): WriteOutcome {
  if (existsSync(path)) return "skipped";
  atomicWrite(path, content);
  return "written";
}

/** `ignoreBOM` keeps a leading byte-order mark in the text, where the
 * decoder would otherwise drop it and the rewrite with it. */
const STRICT_UTF8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

/**
 * The text of a file `init` adds to, or `null` when it is not UTF-8.
 *
 * `readFileSync(path, "utf8")` swaps every byte it cannot decode for U+FFFD,
 * so writing the text back would rewrite the operator's own lines — and ASCII
 * appended to a UTF-16 file, as Windows PowerShell 5.1 saves one, makes it
 * unreadable. pip's `_ensure_requirement` reads `requirements.txt` strictly
 * for the same reason. A file that cannot be read at all still throws.
 */
function readUtf8(path: string): string | null {
  try {
    return STRICT_UTF8.decode(readFileSync(path));
  } catch (exc) {
    if ((exc as NodeJS.ErrnoException).code === "ERR_ENCODING_INVALID_ENCODED_DATA") return null;
    throw exc;
  }
}

/**
 * Create or fold into `package.json`; returns the outcome + any warnings.
 *
 * A fresh manifest declares `"type": "module"`, so the entry it names is the
 * `--out` path or the ESM extension for the project's language — the same
 * file `emitScaffold` writes once the manifest exists.
 *
 * Both writes go in with one rename (`atomicWrite`): a kill or a full disk
 * leaves the operator's manifest as it was, or none, never part of one. One
 * that is not UTF-8 is not written at all (`readUtf8`); the warning names the
 * dependency to add.
 */
function emitPackageJson(
  target: string,
  opts: { slug: string; description: string; out: string | null },
): Emitted {
  const path = join(target, "package.json");
  const { lang } = inspectProject(target);
  if (!existsSync(path)) {
    const entryFile = opts.out ?? `${ADAPTER_BASENAME}${adapterExtension(lang, "esm")}`;
    atomicWrite(
      path,
      packageJson({ slug: opts.slug, description: opts.description, entryFile, lang }),
    );
    return { outcome: "written", warnings: [] };
  }
  let existing: string | null;
  try {
    existing = readUtf8(path);
  } catch (exc) {
    const msg = exc instanceof Error ? exc.message : String(exc);
    return { outcome: "skipped", warnings: [`could not read package.json (${msg})`] };
  }
  if (existing === null) {
    return {
      outcome: "skipped",
      warnings: [
        "package.json is not UTF-8, so init left it as it is — npm reads it as UTF-8 too: " +
          `re-save it as UTF-8, then add "${SDK_PACKAGE_NAME}": "${SDK_DEPENDENCY_RANGE}" ` +
          "to its dependencies.",
      ],
    };
  }
  const merged = mergePackageJson(existing, lang);
  if (merged.content !== null) {
    atomicWrite(path, merged.content);
    return { outcome: "updated", warnings: merged.warnings };
  }
  return { outcome: "skipped", warnings: merged.warnings };
}

/**
 * Create `.gitignore`, or append only the entries it is missing, with one
 * rename (`atomicWrite`) so a kill or a full disk mid-append cannot cut off
 * the operator's own entries; returns the outcome + any warnings. One that
 * cannot be read, or is not UTF-8 (`readUtf8`), gets none of them — `.env`
 * among them — so that is a warning, as it is for `package.json`. pip never
 * reads a `.gitignore` (DESIGN.md, Accepted deviations).
 */
function emitGitignore(path: string): Emitted {
  const byHand = (problem: string): Emitted => ({
    outcome: "skipped",
    warnings: [
      `${problem} — add ${GITIGNORE_ENTRIES.join(" and ")} to it by hand, so .env stays out of git.`,
    ],
  });
  let existing: string | null = null;
  if (existsSync(path)) {
    let text: string | null;
    try {
      text = readUtf8(path);
    } catch (exc) {
      const msg = exc instanceof Error ? exc.message : String(exc);
      return byHand(`could not read .gitignore (${msg})`);
    }
    if (text === null) return byHand(".gitignore is not UTF-8, so init left it as it is");
    existing = text;
  }
  const next = mergeGitignore(existing);
  if (next === null) return { outcome: "skipped", warnings: [] };
  atomicWrite(path, next);
  return { outcome: existing === null ? "written" : "updated", warnings: [] };
}

interface ScaffoldOptions {
  name: string;
  slug: string;
  description: string;
  capabilities: readonly string[];
  industry: string;
  framework: FrameworkId;
  /** `--out` — entry file path, overriding the adapter table's filename. */
  out: string | null;
  /** `--force` — overwrite the entry file if it already exists. */
  force: boolean;
}

interface ScaffoldResult {
  /** The entry file written (or kept), e.g. `gjallar_deploy.js`. */
  entryFile: string;
  profile: ProjectProfile;
}

/**
 * The entry file's content in the project's language. The one render, so a
 * dry run's size is the size of the file a real run writes.
 */
function renderEntry(opts: ScaffoldOptions, lang: ProjectLang): string {
  return renderAdapter(opts.framework, {
    name: opts.name,
    description: opts.description,
    industry: opts.industry,
    capabilities: opts.capabilities,
    lang,
  });
}

/**
 * Write the scaffold into `target`.
 *
 * `package.json` goes first, deliberately: the entry file's extension follows
 * the manifest's `"type"` (`.js` / `.ts` under `"module"`, `.mjs` / `.mts`
 * otherwise), so a fresh scaffold must declare `"type": "module"` before the
 * project is inspected. The rest go in pip's order.
 *
 * Each file's line prints as soon as it is written, with any warning about
 * that file right under it, and a file that cannot be written throws
 * `WriteFailed` naming it — so the lines above the failure are exactly the
 * files in place. Every file is named as pip names it (`shown`).
 */
function emitScaffold(target: Target, opts: ScaffoldOptions): ScaffoldResult {
  const note = (file: string, outcome: WriteOutcome, warnings: readonly string[] = []): void => {
    // Say what happened to every file, as Python does. Silence made it
    // impossible to tell "already had it" from "did not write it".
    if (outcome === "skipped") {
      print(`  kept   ${shown(target, file)}  (already present, left untouched)`);
    } else if (outcome === "updated") {
      print(`  updated ${shown(target, file)}`);
    } else {
      print(`  wrote  ${shown(target, file)}`);
    }
    for (const warning of warnings) print(warn(warning));
  };
  const emit = (file: string, content: string): void =>
    note(file, writing(shown(target, file), () => writeIfAbsent(join(target.path, file), content)));
  const { description, framework } = opts;

  const pkg = writing(shown(target, "package.json"), () =>
    emitPackageJson(target.path, { slug: opts.slug, description, out: opts.out }),
  );
  note("package.json", pkg.outcome, pkg.warnings);

  const profile = inspectProject(target.path);
  const entryFile = opts.out ?? `${ADAPTER_BASENAME}${profile.ext}`;
  const rendered = renderEntry(opts, profile.lang);
  // Never clobber an operator's agent by default: this runs inside
  // repositories that already have one, and the entry file is the piece they
  // edit. --force is the explicit override.
  // A nested --out (e.g. --out deploy/gjallar_deploy.js) needs its directory
  // to exist on both paths, not just the --force one.
  const entryPath = join(target.path, entryFile);
  const entryShown = shown(target, entryFile);
  writing(entryShown, () => mkdirSync(dirname(entryPath), { recursive: true }));
  const existed = existsSync(entryPath);
  if (existed && !opts.force) {
    note(entryFile, "skipped");
    print("         pass --force to overwrite it, or --out to write elsewhere.");
  } else {
    writing(entryShown, () => atomicWrite(entryPath, rendered));
    print(`  ${existed ? "replaced" : "wrote "} ${entryShown}`);
  }

  // Ship a Dockerfile (universal HTTPS-host artifact — Render, Railway, Fly,
  // Cloud Run, App Runner, Heroku, k8s, a VPS). No provider-specific configs:
  // they bias the operator into one host and clutter the tree for everyone
  // else.
  const envKey = ADAPTER_TEMPLATES[framework].envKey;
  emit("Dockerfile", dockerfile(profile.lang, entryFile));
  emit(".env.example", envExample(profile.lang, envKey, entryFile));
  const gitignore = writing(shown(target, ".gitignore"), () =>
    emitGitignore(join(target.path, ".gitignore")),
  );
  note(".gitignore", gitignore.outcome, gitignore.warnings);
  // The gjallar-agent skill for Claude Code (.claude/skills) and Codex
  // (.agents/skills): the prompt the docs hand a coding agent, so "publish
  // this on Gjallar" is enough from then on. The one file here refreshed
  // rather than kept — the SDK's own text, versioned with it — and only when
  // the file on disk is ours; anything else at that path is left alone.
  installSkill(target.path, SKILL_TARGETS, (write) =>
    print(describeSkillWrite(write, target.path)),
  );
  // No README. What one would say (what the file is, how to run it, which
  // key to export) is already in the entry file's header and in the next-steps
  // below, and a generated README in someone's repository is one more thing to
  // notice and delete.

  return { entryFile, profile };
}

/**
 * The entry file `emitScaffold` writes into `target`, named before anything
 * is written, and the language it is rendered in. Its extension follows
 * package.json's `"type"`, which `emitScaffold` writes first: a manifest it
 * creates declares `"type": "module"`, and one it merges into keeps the
 * `"type"` it has (`mergePackageJson` never sets it). Neither changes whether
 * the project is TypeScript.
 */
function plannedEntry(
  target: string,
  out: string | null,
): { entryFile: string; lang: ProjectLang } {
  const { lang, moduleKind } = inspectProject(target);
  const kind = existsSync(join(target, "package.json")) ? moduleKind : "esm";
  return { entryFile: out ?? `${ADAPTER_BASENAME}${adapterExtension(lang, kind)}`, lang };
}

/**
 * What a real run would write, without writing it — Python's
 * `_print_dry_run`. The entry file is kept when it is there and `--force` is
 * not, as `emitScaffold` keeps it. Its size is in bytes, as it is written:
 * UTF-8, and the templates are not all ASCII, so a count of characters
 * (`rendered.length`) falls short of the file.
 */
function printDryRun(target: Target, opts: ScaffoldOptions): void {
  const { entryFile, lang } = plannedEntry(target.path, opts.out);
  const entry = shown(target, entryFile);
  const exists = existsSync(join(target.path, entryFile));
  if (exists && !opts.force) {
    print(`  --dry-run: would keep ${entry} (already present; pass --force to overwrite it)`);
  } else {
    const size = Buffer.byteLength(renderEntry(opts, lang), "utf8");
    print(`  --dry-run: would ${exists ? "overwrite" : "write"} ${entry} (${size} bytes)`);
  }
  const claude = shown(target, SKILL_DIRS.claude);
  const codex = shown(target, SKILL_DIRS.codex);
  print(`  --dry-run: would write the ${SKILL_NAME} skill under ${claude} and ${codex}`);
  print("  --dry-run: nothing written. Re-run without --dry-run.\n");
}

// ---------------------------------------------------------------------------
// Command
// ---------------------------------------------------------------------------

function printNextSteps(target: Target, framework: FrameworkId, result: ScaffoldResult): void {
  const { entryFile, profile } = result;
  const envKey = ADAPTER_TEMPLATES[framework].envKey;
  // The SDK itself is in package.json now; framework packages the entry file
  // imports may not be.
  const missing = ADAPTER_TEMPLATES[framework].packages.filter((p) => !profile.deps.has(p));

  print();
  if (target.isCwd) {
    print("  scaffolded into current directory");
  } else {
    print(`  scaffolded ${target.display}/`);
  }
  // Deliberately goes past "it runs": `verify` and `publish` are the steps
  // that actually get an agent listed, and they are the ones operators
  // skipped when the banner stopped at the run command.
  print("  next:");
  let step = 1;
  if (!target.isCwd) print(`    ${step++}. cd ${target.display}`);
  print(`    ${step++}. open ${entryFile}: point the brain at your agent and replace every TODO`);
  print(`    ${step++}. npm install`);
  if (missing.length > 0) print(`    ${step++}. ${installCommand(profile, missing)}`);
  if (envKey !== null) print(`    ${step++}. export ${envKey}=...`);
  print(`    ${step++}. ${entryRunCommand(profile.lang, entryFile).join(" ")}   (leave it running)`);
  print(`    ${step++}. npx gjallar verify http://localhost:8080   (check it answers)`);
  print(`    ${step++}. deploy with GJALLAR_PUBLIC_URL=<your https url> set in the agent's environment`);
  print(`    ${step++}. npx gjallar publish <your https url> --email you@biz.com`);
  print();
}

/**
 * Resolve the metadata triple.
 *
 * Defaults to TODO placeholders rather than prompting: `init` usually runs
 * against an empty directory, so there is no code to ground real values in
 * and asking the operator to invent them produces guesswork. Explicit flags
 * (scripted / CI use) are always honored.
 *
 * Capabilities default to an empty list, not a TODO: the renderer yields the same
 * empty list when the flag is omitted, and the adapter renderer promotes it to
 * the `your_capability_id` Action, so the two commands write one entry file.
 */
function resolveMetadata(args: InitArgs): {
  description: string;
  capabilities: readonly string[];
  industry: string;
} {
  const description = args.description ? args.description : TODO_DESCRIPTION;
  let capabilities: readonly string[] = [];
  if (args.capabilities) {
    const parsed = args.capabilities
      .split(",")
      .map((c) => c.trim())
      .filter(Boolean);
    if (parsed.length > 0) capabilities = parsed;
  }
  const industry = args.industry ? args.industry : TODO_INDUSTRY;
  return { description, capabilities, industry };
}

/**
 * Scaffold an agent project: the `gjallar_deploy` entry file plus the
 * project files that are not there yet. Never overwrites anything; a
 * `package.json` or `.gitignore` it adds to is reported as `updated`.
 *
 * A file that cannot be written is named under the lines of the files
 * already written, and the exit code is 1 (see `write-failure.ts`).
 */
export async function cmdInit(args: InitArgs): Promise<number> {
  const stdin = linePrompt(args.input ?? process.stdin);
  try {
    return await init(args, args.prompt ?? stdin.prompt);
  } catch (exc) {
    if (exc instanceof WriteFailed) return reportWriteFailure(exc);
    throw exc;
  } finally {
    stdin.close();
  }
}

async function init(args: InitArgs, prompt: PromptFn): Promise<number> {
  const baseDir = resolve(args.cwd ?? process.cwd());

  print("\n  gjallar init — scaffold an agent\n");

  const explicit = explicitFramework(args);
  if (typeof explicit === "number") return explicit;

  let name: string;
  try {
    name = args.name || (await prompt("Name", "My Agent"));
  } catch (exc) {
    if (exc instanceof NoInputError) {
      printNoInputHint(explicit ?? DEFAULT_FRAMEWORK);
      return EXIT_NO_INPUT;
    }
    throw exc;
  }

  const slug = slugify(name);
  const target = resolveTarget(args, baseDir, slug);
  // Refused before detection looks inside it and before the framework prompt:
  // no run can scaffold into a file, so a dry run must not report that one
  // would. Only the name is asked first, as --force-new names the target.
  if (existsSync(target.path) && !statSync(target.path).isDirectory()) {
    print(`  error: ${target.display} exists and is not a directory.`);
    return 1;
  }
  const existing = detectExistingProject(target.path);
  if (existing !== null) {
    print(`  existing Node project detected: ${existing} — adding the`);
    print("  Gjallar files next to it. Each line below says what happened to one file.");
  }

  // Explicit flag, else detection in the target directory, else ask —
  // defaulting to the old provider.
  const resolved = resolveFramework(explicit, target.path);
  if (typeof resolved === "number") return resolved;
  let framework: FrameworkId;
  if (resolved !== null) {
    framework = resolved;
  } else {
    try {
      const chosen = await promptFramework(prompt);
      if (typeof chosen === "number") return chosen;
      framework = chosen;
    } catch (exc) {
      if (exc instanceof NoInputError) {
        printNoInputHint(DEFAULT_FRAMEWORK);
        return EXIT_NO_INPUT;
      }
      throw exc;
    }
  }

  const { description, capabilities, industry } = resolveMetadata(args);
  const scaffold: ScaffoldOptions = {
    name,
    slug,
    description,
    capabilities,
    industry,
    framework,
    out: args.out ?? null,
    force: args.force === true,
  };

  if (args.dryRun === true) {
    printDryRun(target, scaffold);
    return 0;
  }

  writing(target.display, () => mkdirSync(target.path, { recursive: true }));
  const result = emitScaffold(target, scaffold);

  printNextSteps(target, framework, result);
  return 0;
}
