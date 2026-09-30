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
import { createInterface } from "node:readline/promises";
import { dirname, extname, join, resolve } from "node:path";

import { atomicWrite } from "../atomic-write.js";
import {
  ADAPTER_BASENAME,
  ADAPTER_TEMPLATES,
  SUPPORTED_FRAMEWORKS,
  renderAdapter,
} from "../adapters.js";
import type { FrameworkId } from "../adapters.js";
import {
  GITIGNORE_ENTRIES,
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
import { SKILL_TARGETS, describeSkillWrite, installSkill } from "./skill.js";
import { adapterExtension, inspectProject } from "../project-detection.js";
import type { ProjectProfile } from "../project-detection.js";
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
  /** Interactive prompt implementation. Defaults to a readline prompt. */
  prompt?: PromptFn;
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
 * project, else `null`.
 *
 * An existing project is scaffolded IN PLACE (the entry file lands next to
 * the code) rather than in a nested subdirectory.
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
  /** `path` is the directory the operator ran the command in. */
  isCwd: boolean;
  /** What to print — `--dir` verbatim, or the slug. */
  display: string;
  /** Why the cwd was treated as an existing project, if it was. */
  detected: string | null;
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
    const path = resolve(baseDir, args.dir);
    return { path, isCwd: path === baseDir, display: args.dir, detected: null };
  }
  if (args.forceNew) {
    return { path: resolve(baseDir, slug), isCwd: false, display: slug, detected: null };
  }
  return {
    path: baseDir,
    isCwd: true,
    display: ".",
    detected: detectExistingProject(baseDir),
  };
}

// ---------------------------------------------------------------------------
// Prompting
// ---------------------------------------------------------------------------

/** Raised when no answer can be read (no TTY, or stdin closed mid-prompt). */
class NoInputError extends Error {}

/**
 * Default prompt: readline on a TTY.
 *
 * Python's `_prompt` exits 130 on EOF (a non-interactive stdin). Node reaches
 * the same situation before reading a byte — `process.stdin.isTTY` is falsy —
 * so we surface it up front, with the flags that make `init` scriptable,
 * instead of hanging or inventing a project name in CI.
 */
const readlinePrompt: PromptFn = async (message, defaultValue) => {
  if (!process.stdin.isTTY) throw new NoInputError();
  const rl = createInterface({ input: process.stdin, output: process.stdout });
  try {
    const suffix = defaultValue ? ` [${defaultValue}]` : "";
    const answer = await rl.question(`  ${message}${suffix}: `);
    return answer.trim() || defaultValue;
  } catch {
    throw new NoInputError();
  } finally {
    rl.close();
  }
};

function printNoInputGuidance(): void {
  print();
  print("  no interactive terminal — pass the values as flags:");
  print(`    gjallar init --name "My Agent" --framework ${DEFAULT_FRAMEWORK}`);
  print();
}

// ---------------------------------------------------------------------------
// Framework selection
// ---------------------------------------------------------------------------

/**
 * The framework the operator asked for by flag, before validation: the
 * `--framework` value, else the deprecated `--provider` mapped through
 * `PROVIDER_ALIASES` (printing one deprecation line), else `null`. Returns an
 * exit code for a `--provider` value the alias table does not know.
 */
function requestedFramework(args: InitArgs): string | number | null {
  if (args.framework) return args.framework;
  if (!args.provider) return null;
  const provider = args.provider.toLowerCase();
  const mapped = PROVIDER_ALIASES[provider];
  if (mapped === undefined) {
    print(
      `  error: unknown provider '${provider}'. ` +
        `use --framework <${SUPPORTED_FRAMEWORKS.join("|")}>.`,
    );
    return 1;
  }
  print(
    `  --provider is deprecated and will be removed in the next release; ` +
      `use --framework ${mapped}.`,
  );
  return mapped;
}

/**
 * Ask which framework to scaffold when nothing was requested or detected.
 * Only the choose-only keys are offered — by the time we get here detection
 * has found no framework, so those are the realistic answers — but any table
 * key (or a deprecated provider name) is accepted.
 */
async function promptFramework(prompt: PromptFn): Promise<FrameworkId | number> {
  const answer = (await prompt("Framework (anthropic/openai/custom)", DEFAULT_FRAMEWORK))
    .toLowerCase();
  const alias = Object.prototype.hasOwnProperty.call(PROVIDER_ALIASES, answer)
    ? PROVIDER_ALIASES[answer]
    : undefined;
  return validateFrameworkKey(alias ?? answer);
}

// ---------------------------------------------------------------------------
// File emission
// ---------------------------------------------------------------------------

/** One emitted file and what happened to it (for the operator-facing log). */
type WriteOutcome = "written" | "skipped" | "updated";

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

/**
 * Create or fold into `package.json`; returns the outcome + any warnings.
 *
 * A fresh manifest declares `"type": "module"`, so the entry it names is the
 * `--out` path or the ESM extension for the project's language — the same
 * file `emitScaffold` writes once the manifest exists.
 *
 * Both writes go in with one rename (`atomicWrite`): a kill or a full disk
 * leaves the operator's manifest as it was, or none, never part of one.
 */
function emitPackageJson(
  target: string,
  opts: { slug: string; description: string; out: string | null },
): { outcome: WriteOutcome; warnings: readonly string[] } {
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
  let existing: string;
  try {
    existing = readFileSync(path, "utf8");
  } catch (exc) {
    const msg = exc instanceof Error ? exc.message : String(exc);
    return { outcome: "skipped", warnings: [`could not read package.json (${msg})`] };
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
 * cannot be read gets none of them — `.env` among them — so that is a
 * warning, as an unreadable `package.json` is. pip never reads a
 * `.gitignore` (DESIGN.md, Accepted deviations).
 */
function emitGitignore(path: string): { outcome: WriteOutcome; warnings: readonly string[] } {
  let existing: string | null = null;
  if (existsSync(path)) {
    try {
      existing = readFileSync(path, "utf8");
    } catch (exc) {
      const msg = exc instanceof Error ? exc.message : String(exc);
      const entries = GITIGNORE_ENTRIES.join(" and ");
      return {
        outcome: "skipped",
        warnings: [
          `could not read .gitignore (${msg}) — add ${entries} to it by hand, so .env stays out of git.`,
        ],
      };
    }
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
  /** Files that were already there and were left untouched. */
  skipped: readonly string[];
  /** Operator-facing warnings, so the caller owns all the printing. */
  warnings: readonly string[];
}

/**
 * Write the scaffold into `target`.
 *
 * `package.json` goes first, deliberately: the entry file's extension follows
 * the manifest's `"type"` (`.js` / `.ts` under `"module"`, `.mjs` / `.mts`
 * otherwise), so a fresh scaffold must declare `"type": "module"` before the
 * project is inspected.
 *
 * Each file's line prints as soon as it is written, and a file that cannot
 * be written throws `WriteFailed` naming it — so the lines above the failure
 * are exactly the files in place.
 */
function emitScaffold(target: string, opts: ScaffoldOptions): ScaffoldResult {
  const skipped: string[] = [];
  const warnings: string[] = [];
  const note = (file: string, outcome: WriteOutcome): void => {
    // Say what happened to every file, as Python does. Silence made it
    // impossible to tell "already had it" from "did not write it".
    if (outcome === "skipped") {
      skipped.push(file);
      print(`  kept   ${file}  (already present, left untouched)`);
    } else if (outcome === "updated") {
      print(`  updated ${file}`);
    } else {
      print(`  wrote  ${file}`);
    }
  };
  const emit = (file: string, content: string): void =>
    note(file, writing(file, () => writeIfAbsent(join(target, file), content)));
  const { name, description, framework } = opts;

  const pkg = writing("package.json", () =>
    emitPackageJson(target, { slug: opts.slug, description, out: opts.out }),
  );
  note("package.json", pkg.outcome);
  warnings.push(...pkg.warnings);

  const profile = inspectProject(target);
  const entryFile = opts.out ?? `${ADAPTER_BASENAME}${profile.ext}`;
  const rendered = renderAdapter(framework, {
    name,
    description,
    industry: opts.industry,
    capabilities: opts.capabilities,
    lang: profile.lang,
  });
  // Never clobber an operator's agent by default: this runs inside
  // repositories that already have one, and the entry file is the piece they
  // edit. --force is the explicit override.
  // A nested --out (e.g. --out deploy/gjallar_deploy.js) needs its directory
  // to exist on both paths, not just the --force one.
  const entryPath = join(target, entryFile);
  writing(entryFile, () => mkdirSync(dirname(entryPath), { recursive: true }));
  const existed = existsSync(entryPath);
  if (existed && !opts.force) {
    note(entryFile, "skipped");
    print("         pass --force to overwrite it, or --out to write elsewhere.");
  } else {
    writing(entryFile, () => atomicWrite(entryPath, rendered));
    print(`  ${existed ? "replaced" : "wrote "} ${entryFile}`);
  }

  const gitignore = writing(".gitignore", () => emitGitignore(join(target, ".gitignore")));
  note(".gitignore", gitignore.outcome);
  warnings.push(...gitignore.warnings);

  // Ship a Dockerfile (universal HTTPS-host artifact — Render, Railway, Fly,
  // Cloud Run, App Runner, Heroku, k8s, a VPS). No provider-specific configs:
  // they bias the operator into one host and clutter the tree for everyone
  // else.
  const envKey = ADAPTER_TEMPLATES[framework].envKey;
  emit("Dockerfile", dockerfile(profile.lang, entryFile));
  emit(".env.example", envExample(profile.lang, envKey, entryFile));
  // The gjallar-agent skill for Claude Code (.claude/skills) and Codex
  // (.agents/skills): the prompt the docs hand a coding agent, so "publish
  // this on Gjallar" is enough from then on. The one file here refreshed
  // rather than kept — the SDK's own text, versioned with it — and only when
  // the file on disk is ours; anything else at that path is left alone.
  installSkill(target, SKILL_TARGETS, (write) => print(describeSkillWrite(write, target)));
  // No README. What one would say (what the file is, how to run it, which
  // key to export) is already in the entry file's header and in the next-steps
  // below, and a generated README in someone's repository is one more thing to
  // notice and delete.

  return { entryFile, profile, skipped, warnings };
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
  if (framework === "custom") {
    print();
    print(`  ${entryFile} ships an echo handler — replace it with your agent logic.`);
  }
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
  try {
    return await init(args);
  } catch (exc) {
    if (exc instanceof WriteFailed) return reportWriteFailure(exc);
    throw exc;
  }
}

async function init(args: InitArgs): Promise<number> {
  const baseDir = resolve(args.cwd ?? process.cwd());
  const prompt = args.prompt ?? readlinePrompt;

  print("\n  gjallar init — scaffold an agent project\n");

  const requested = requestedFramework(args);
  if (typeof requested === "number") return requested;

  let name: string;
  try {
    name = args.name || (await prompt("Name", "My Agent"));
  } catch (exc) {
    if (exc instanceof NoInputError) {
      printNoInputGuidance();
      return EXIT_NO_INPUT;
    }
    throw exc;
  }

  const slug = slugify(name);
  const target = resolveTarget(args, baseDir, slug);
  if (target.detected !== null) {
    print(`  detected existing Node project (${target.detected}) — adding the`);
    print("  Gjallar files next to it. Each line below says what happened to one file.");
  }

  // Explicit flag, else detection in the target directory, else ask —
  // defaulting to the old provider.
  const resolved = resolveFramework(requested, target.path);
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
        printNoInputGuidance();
        return EXIT_NO_INPUT;
      }
      throw exc;
    }
  }

  const { description, capabilities, industry } = resolveMetadata(args);

  if (args.dryRun === true) {
    print(`  --dry-run: would scaffold ${framework} into ${target.display}`);
    print("  --dry-run: would write the gjallar-agent skill under .claude/skills and .agents/skills");
    print("  --dry-run: nothing written. Re-run without --dry-run.\n");
    return 0;
  }

  writing(target.display, () => mkdirSync(target.path, { recursive: true }));
  const result = emitScaffold(target.path, {
    name,
    slug,
    description,
    capabilities,
    industry,
    framework,
    out: args.out ?? null,
    force: args.force === true,
  });

  if (result.skipped.length > 0) {
    print();
    print(`  kept existing ${result.skipped.join(", ")} (not overwritten)`);
  }
  for (const warning of result.warnings) {
    print(`  warning: ${warning}`);
  }

  printNextSteps(target, framework, result);
  return 0;
}
