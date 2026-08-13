/**
 * `gjallar init` — scaffold a NEW agent project.
 *
 * Port of the Python SDK's `_init_cmd.py`, translated to the Node ecosystem.
 * The command logic (target-directory rules, refuse-to-clobber, the
 * redirect-to-`wrap` guard, the TODO-placeholder metadata policy) is
 * preserved; the emitted artifacts are Node's: `main.js`, `package.json`
 * (with the load-bearing `"type": "module"`), a Node `.gitignore`, a
 * `node:20-slim` Dockerfile.
 *
 * Public surface:
 *   - `looksEmpty(dir)`            — directory-emptiness check, ignores dotfiles
 *   - `detectExistingProject(dir)` — heuristic for "this is already a Node project"
 *   - `cmdInit(args)`              — main entry point (returns the exit code)
 */

import {
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { createInterface } from "node:readline/promises";
import { extname, join, resolve } from "node:path";

import {
  DOCKERFILE,
  ENV_EXAMPLE,
  PROVIDER_ENV_KEY,
  SCAFFOLD_PROVIDERS,
  TODO_CAPABILITIES,
  TODO_DESCRIPTION,
  TODO_INDUSTRY,
  isScaffoldProvider,
  mainJs,
  mergeGitignore,
  mergePackageJson,
  packageJson,
  readme,
  slugify,
} from "../templates.js";
import type { ScaffoldProvider } from "../templates.js";

const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

/** Exit code Python's `_prompt` uses when it cannot read an answer (EOF/^C). */
const EXIT_NO_INPUT = 130;

/** Source extensions that mark a directory as "already a JS/TS project". */
const SOURCE_EXTENSIONS = new Set([".js", ".mjs", ".cjs", ".ts", ".mts", ".cts"]);

/** Ask the operator for a value. Injectable so tests never touch stdin. */
export type PromptFn = (message: string, defaultValue: string) => Promise<string>;

export interface InitArgs {
  name?: string | null;
  description?: string | null;
  /** Comma-separated, mirroring Python's `--capabilities`. */
  capabilities?: string | null;
  industry?: string | null;
  /** `claude` | `openai` | `custom`. */
  provider?: string | null;
  /** Target directory (default: cwd when empty, else the name's slug). */
  dir?: string | null;
  forceNew?: boolean;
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
 * Used to redirect the operator to `gjallar wrap` when `init` would otherwise
 * create a nested scaffold inside an existing codebase. Deliberately
 * conservative — only obvious signals, never a stray file:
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

// ---------------------------------------------------------------------------
// File emission
// ---------------------------------------------------------------------------

/** One emitted file and what happened to it (for the operator-facing log). */
type WriteOutcome = "written" | "skipped" | "updated";

/**
 * Write `content` to `path` unless a file is already there.
 *
 * Python writes unconditionally because its target directory is always empty.
 * Ours can be non-empty in exactly one case — `--dir .` inside a directory
 * the operator chose — and clobbering their `README.md` (or, worse, their
 * `main.js`) there is not a scaffolding step, it's data loss.
 */
function writeIfAbsent(path: string, content: string): WriteOutcome {
  if (existsSync(path)) return "skipped";
  writeFileSync(path, content);
  return "written";
}

/** Create or fold into `package.json`; returns the outcome + any warnings. */
function emitPackageJson(
  path: string,
  opts: { slug: string; description: string },
): { outcome: WriteOutcome; warnings: readonly string[] } {
  if (!existsSync(path)) {
    writeFileSync(path, packageJson(opts));
    return { outcome: "written", warnings: [] };
  }
  let existing: string;
  try {
    existing = readFileSync(path, "utf8");
  } catch (exc) {
    const msg = exc instanceof Error ? exc.message : String(exc);
    return { outcome: "skipped", warnings: [`could not read package.json (${msg})`] };
  }
  const merged = mergePackageJson(existing);
  if (merged.content !== null) {
    writeFileSync(path, merged.content);
    return { outcome: "updated", warnings: merged.warnings };
  }
  return { outcome: "skipped", warnings: merged.warnings };
}

/** Create `.gitignore`, or append only the entries it is missing. */
function emitGitignore(path: string): WriteOutcome {
  let existing: string | null = null;
  if (existsSync(path)) {
    try {
      existing = readFileSync(path, "utf8");
    } catch {
      return "skipped";
    }
  }
  const next = mergeGitignore(existing);
  if (next === null) return "skipped";
  writeFileSync(path, next);
  return existing === null ? "written" : "updated";
}

interface ScaffoldOptions {
  name: string;
  slug: string;
  description: string;
  capabilities: readonly string[];
  industry: string;
  provider: ScaffoldProvider;
}

/**
 * Write the scaffold into `target`.
 *
 * Returns the files that were already there (left untouched) and any
 * operator-facing warnings, so the caller owns all the printing.
 */
function emitScaffold(
  target: string,
  opts: ScaffoldOptions,
): { skipped: readonly string[]; warnings: readonly string[] } {
  const skipped: string[] = [];
  const warnings: string[] = [];
  const note = (file: string, outcome: WriteOutcome): void => {
    if (outcome === "skipped") skipped.push(file);
  };

  const { name, description, provider } = opts;
  // `opts` is a superset of MainJsOptions (it carries `slug` too) — passing it
  // straight through keeps the field list in one place.
  note("main.js", writeIfAbsent(join(target, "main.js"), mainJs(opts)));

  const pkg = emitPackageJson(join(target, "package.json"), { slug: opts.slug, description });
  warnings.push(...pkg.warnings);

  emitGitignore(join(target, ".gitignore"));

  // Ship a Dockerfile (universal HTTPS-host artifact — Render, Railway, Fly,
  // Cloud Run, App Runner, Heroku, k8s, a VPS). No provider-specific configs:
  // they bias the operator into one host and clutter the tree for everyone
  // else.
  note("Dockerfile", writeIfAbsent(join(target, "Dockerfile"), DOCKERFILE));
  note(".env.example", writeIfAbsent(join(target, ".env.example"), ENV_EXAMPLE));
  note(
    "README.md",
    writeIfAbsent(join(target, "README.md"), readme(name, description, provider)),
  );

  return { skipped, warnings };
}

// ---------------------------------------------------------------------------
// Command
// ---------------------------------------------------------------------------

function printWrapRedirect(detected: string): void {
  print();
  print(`  detected existing Node project (${detected})`);
  print();
  print("  `gjallar init` scaffolds a NEW project. For existing code,");
  print("  run `gjallar wrap` instead — it generates a single adapter");
  print("  file (gjallar_deploy.js) that imports your agent and wires");
  print("  the Gjallar endpoints. Your existing files stay untouched.");
  print();
  print("    gjallar wrap --framework <your-framework>");
  print();
  print("  To scaffold a new project here anyway (in a subdirectory),");
  print("  re-run with --force-new.");
  print();
}

function printNextSteps(
  target: string,
  isCwd: boolean,
  provider: ScaffoldProvider,
  envKey: string,
): void {
  print();
  if (isCwd) {
    print("  scaffolded into current directory");
  } else {
    print(`  scaffolded ${target}/`);
  }
  print("  next:");
  if (!isCwd) print(`    cd ${target}`);
  print("    npm install");
  if (envKey) print(`    export ${envKey}=...`);
  print("    node main.js");
  print();
  print("  then, in a second terminal (leave the agent running):");
  print("    gjallar verify http://localhost:8080");
  if (provider === "custom") {
    print();
    print("  main.js ships an echo handler — replace it with your agent logic.");
  }
  print();
}

/**
 * Resolve the metadata triple.
 *
 * Defaults to TODO placeholders rather than prompting: `init` runs against an
 * empty directory, so there is no code to ground real values in and asking
 * the operator to invent them produces guesswork. Explicit flags (scripted /
 * CI use) are always honored.
 */
function resolveMetadata(args: InitArgs): {
  description: string;
  capabilities: readonly string[];
  industry: string;
} {
  const description = args.description ? args.description : TODO_DESCRIPTION;
  let capabilities: readonly string[] = TODO_CAPABILITIES;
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
 * Generate a fresh agent scaffold.
 *
 * Refuses to run inside an existing Node project (where the operator almost
 * certainly wants `gjallar wrap`). Override with `--force-new` to proceed
 * anyway — the scaffold then lands in a subdirectory named after the agent's
 * slug.
 */
export async function cmdInit(args: InitArgs): Promise<number> {
  const baseDir = resolve(args.cwd ?? process.cwd());
  const prompt = args.prompt ?? readlinePrompt;

  // Redirect to `wrap` when the cwd already looks like a Node project. This
  // prevents the common surprise where `init` creates a nested subdirectory
  // inside an existing codebase when the operator wanted to integrate.
  if (!args.forceNew) {
    const detected = detectExistingProject(baseDir);
    if (detected) {
      printWrapRedirect(detected);
      return 1;
    }
  }

  print("\n  gjallar init — scaffold a new agent\n");

  let name: string;
  let providerInput: string;
  try {
    name = args.name || (await prompt("Name", "My Agent"));
    providerInput = args.provider || (await prompt("LLM (claude/openai/custom)", "claude"));
  } catch (exc) {
    if (exc instanceof NoInputError) {
      print();
      print("  no interactive terminal — pass the values as flags:");
      print('    gjallar init --name "My Agent" --provider claude');
      print();
      return EXIT_NO_INPUT;
    }
    throw exc;
  }

  const provider = providerInput.toLowerCase();
  if (!isScaffoldProvider(provider)) {
    print(
      `  error: unknown provider '${provider}'. use ${SCAFFOLD_PROVIDERS.join(", ")}.`,
    );
    return 1;
  }

  const { description, capabilities, industry } = resolveMetadata(args);

  // Target directory rules (same three, in the same order, as Python):
  //   1. `--dir` wins.
  //   2. else, an empty-looking cwd (dotfiles don't count) scaffolds in place
  //      — the `mkdir foo && cd foo && gjallar init` path.
  //   3. else, a subdirectory named after the agent's slug.
  const slug = slugify(name);
  let target: string;
  if (args.dir) {
    target = resolve(baseDir, args.dir);
  } else if (looksEmpty(baseDir)) {
    target = baseDir;
  } else {
    target = resolve(baseDir, slug);
  }
  const isCwd = target === baseDir;
  const displayTarget = args.dir ? args.dir : slug;

  // Writing into the cwd is fine even with dotfiles present — that case is
  // explicitly allowed. The only hard refusal is a subdirectory that already
  // exists and holds real content.
  if (!isCwd && existsSync(target)) {
    const occupied = readdirSync(target).some((entry) => !entry.startsWith("."));
    if (occupied) {
      print(`  error: ${displayTarget} exists and is not empty`);
      return 1;
    }
  }
  mkdirSync(target, { recursive: true });

  const { skipped, warnings } = emitScaffold(target, {
    name,
    slug,
    description,
    capabilities,
    industry,
    provider,
  });

  if (skipped.length > 0) {
    print();
    print(`  kept existing ${skipped.join(", ")} (not overwritten)`);
  }
  for (const warning of warnings) {
    print(`  warning: ${warning}`);
  }

  printNextSteps(displayTarget, isCwd, provider, PROVIDER_ENV_KEY[provider]);
  return 0;
}
