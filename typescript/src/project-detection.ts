/**
 * Auto-detect the agent framework for `gjallar init` (Node/JS edition).
 *
 * Port of the Python SDK's `project_detection.py` retargeted at the JavaScript
 * ecosystem: the signals are `package.json` dependencies plus source imports
 * instead of `requirements.txt` / `pyproject.toml` plus Python imports.
 *
 * Detection is signal-driven (deps + imports), never guesswork:
 *
 *   - `mastra`            — `@mastra/core` dep OR an `@mastra/core` import
 *   - `langgraph`         — `@langchain/langgraph` dep OR import
 *   - `langchain`         — `langchain` / `@langchain/*` dep OR import
 *   - `openai-agents`     — `@openai/agents` dep OR import
 *   - `claude-agent-sdk`  — `@anthropic-ai/claude-agent-sdk` dep OR import
 *   - `vercel-ai`         — `ai` / `@ai-sdk/*` dep OR import
 *   - `custom`            — NOT detectable; the fallback when nothing matches
 *   - `anthropic` / `openai` — NOT detectable either; choose-only table keys
 *
 * {@link detectFrameworks} returns an ordered list of detected names
 * (strongest signal first, by detector priority — deterministic, not scored).
 * An empty list means nothing matched and the caller falls back to `custom`.
 * Multiple entries mean the project blends frameworks and the caller should
 * surface the ambiguity rather than guess.
 *
 * Design constraints (inherited from the Python module):
 *
 *   - **Cheap.** Must finish well under a second on any reasonable project.
 *     The source scan is capped at 200 files and never descends into
 *     vendored/build directories (`node_modules`, `dist`, `.git`, ...).
 *   - **Built-ins only.** `node:fs` / `node:path`; zero runtime dependencies.
 *   - **Forgiving.** Malformed manifests, unreadable paths, exotic encodings —
 *     all are "no signal here, move on". Detection failing must never block
 *     `gjallar init`.
 *
 * Deviation from Python (deliberate): we do NOT read lockfiles. Python's
 * `uv.lock` / `poetry.lock` readers are authoritative there, but a JS lockfile
 * lists the full *transitive* closure — `@langchain/core` and `ai` show up
 * under half of npm, so lockfile-derived signals would fire constantly and
 * falsely. Declared `dependencies` / `devDependencies` are the honest signal.
 */

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";

import { logger } from "./logger.js";

/** Directories we never recurse into — vendored deps, build output, VCS data. */
const SKIP_DIRS: ReadonlySet<string> = new Set([
  "node_modules",
  ".git",
  ".hg",
  ".svn",
  ".yarn",
  ".pnpm-store",
  ".next",
  ".nuxt",
  ".svelte-kit",
  ".turbo",
  ".vercel",
  ".output",
  ".cache",
  "dist",
  "build",
  "out",
  "coverage",
  ".venv",
  "venv",
  "__pycache__",
]);

/** Cap the source scan so detection stays fast on huge monorepos. */
export const MAX_SOURCE_FILES = 200;

/**
 * Where a project still calls OpenAI's Assistants API: `[path relative to the
 * project root, POSIX separators; 1-based line]`, in scan order. `truncated`
 * means the file budget ran out first, so a short list is "not found in the
 * files read", never "not there". Port of Python's `AssistantsApiScan`.
 */
export interface AssistantsApiScan {
  readonly sites: readonly (readonly [string, number])[];
  readonly truncated: boolean;
}

/**
 * Cap the manifest walk. Monorepos commonly nest agent projects 2-3 levels
 * deep (`apps/voyager/`, `packages/agents/support/`); anything deeper is
 * unusual and not worth the walk cost.
 */
const MAX_MANIFEST_DEPTH = 3;
const MAX_MANIFEST_FILES = 50;

const SOURCE_EXTENSIONS: readonly string[] = [
  ".js",
  ".mjs",
  ".cjs",
  ".jsx",
  ".ts",
  ".mts",
  ".cts",
  ".tsx",
];

// ---------------------------------------------------------------------------
// Filesystem walking
// ---------------------------------------------------------------------------

function safeReadDir(dir: string): { name: string; isDir: boolean }[] {
  try {
    return readdirSync(dir, { withFileTypes: true }).map((e) => ({
      name: e.name,
      isDir: e.isDirectory(),
    }));
  } catch {
    // Permission errors, races, dangling symlinks — no signal here, move on.
    return [];
  }
}

function safeReadText(path: string): string | null {
  try {
    return readFileSync(path, "utf8");
  } catch {
    return null;
  }
}

/** Yield up to `maxFiles` source paths under `root`, skipping vendored dirs. */
function* iterSourceFiles(root: string, maxFiles = MAX_SOURCE_FILES): Generator<string> {
  let count = 0;
  const queue: string[] = [root];
  while (queue.length > 0) {
    const dir = queue.shift() as string;
    for (const entry of safeReadDir(dir)) {
      if (entry.isDir) {
        if (!SKIP_DIRS.has(entry.name) && !entry.name.startsWith(".")) {
          queue.push(join(dir, entry.name));
        }
        continue;
      }
      if (SOURCE_EXTENSIONS.some((ext) => entry.name.endsWith(ext))) {
        yield join(dir, entry.name);
        count += 1;
        if (count >= maxFiles) return;
      }
    }
  }
}

/** Yield `package.json` paths under `root`, depth- and count-capped. */
function* iterManifestFiles(
  root: string,
  maxDepth = MAX_MANIFEST_DEPTH,
  maxFiles = MAX_MANIFEST_FILES,
): Generator<string> {
  let count = 0;
  const queue: { dir: string; depth: number }[] = [{ dir: root, depth: 0 }];
  while (queue.length > 0) {
    const { dir, depth } = queue.shift() as { dir: string; depth: number };
    for (const entry of safeReadDir(dir)) {
      if (entry.isDir) {
        if (depth + 1 < maxDepth && !SKIP_DIRS.has(entry.name) && !entry.name.startsWith(".")) {
          queue.push({ dir: join(dir, entry.name), depth: depth + 1 });
        }
        continue;
      }
      if (entry.name === "package.json") {
        yield join(dir, entry.name);
        count += 1;
        if (count >= maxFiles) return;
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Manifest parsing
// ---------------------------------------------------------------------------

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Parse a `package.json`, returning `null` on anything unreadable/malformed. */
export function readPackageJson(path: string): Record<string, unknown> | null {
  const text = safeReadText(path);
  if (text === null) return null;
  try {
    const parsed: unknown = JSON.parse(text);
    return isRecord(parsed) ? parsed : null;
  } catch {
    logger.debug(`init: unparsable package.json at ${path}`);
    return null;
  }
}

/** Lowercased package names declared by one manifest (deps + devDeps). */
function declaredDeps(manifest: Record<string, unknown>): Set<string> {
  const out = new Set<string>();
  for (const field of ["dependencies", "devDependencies"]) {
    const table = manifest[field];
    if (!isRecord(table)) continue;
    for (const name of Object.keys(table)) out.add(name.toLowerCase());
  }
  return out;
}

/** Union of declared dependencies across every manifest under `root`. */
function collectDeps(root: string): Set<string> {
  const deps = new Set<string>();
  for (const path of iterManifestFiles(root)) {
    const manifest = readPackageJson(path);
    if (manifest === null) continue;
    for (const name of declaredDeps(manifest)) deps.add(name);
  }
  return deps;
}

// ---------------------------------------------------------------------------
// Per-framework detectors
// ---------------------------------------------------------------------------

/** A line comment or JSDoc line; shared by import matching and the Assistants scan. */
function isCommentLine(line: string): boolean {
  const t = line.trimStart();
  return t.startsWith("//") || t.startsWith("*") || t.startsWith("/*");
}

/**
 * Drop line comments before import matching so a commented-out
 * `// import { Agent } from "@mastra/core"` (or a package name mentioned in a
 * JSDoc block) does not fire a detector. This is the JS analogue of Python's
 * start-of-line anchoring.
 */
function stripCommentLines(src: string): string {
  return src
    .split("\n")
    .filter((line) => !isCommentLine(line))
    .join("\n");
}

/**
 * Match `from "pkg"`, `import "pkg"`, `import("pkg")` and `require("pkg")`,
 * including deep paths (`"@mastra/core/agent"`). `pkgPattern` is a regex
 * fragment for the *package* portion only.
 */
function importRe(pkgPattern: string): RegExp {
  return new RegExp(
    String.raw`(?:\bfrom|\bimport|\brequire)\s*\(?\s*['"]` +
      pkgPattern +
      String.raw`(?:/[^'"]*)?['"]`,
  );
}

function hasDep(deps: ReadonlySet<string>, ...names: readonly string[]): boolean {
  return names.some((n) => deps.has(n));
}

function hasScopedDep(deps: ReadonlySet<string>, prefix: string): boolean {
  for (const name of deps) {
    if (name.startsWith(prefix)) return true;
  }
  return false;
}

const MASTRA_IMPORT_RE = importRe(String.raw`@mastra/[a-z-]+`);
const LANGGRAPH_IMPORT_RE = importRe(String.raw`@langchain/langgraph[a-z-]*`);
const LANGCHAIN_IMPORT_RE = importRe(String.raw`(?:langchain|@langchain/(?!langgraph)[a-z-]+)`);
const OPENAI_AGENTS_IMPORT_RE = importRe(String.raw`@openai/agents[a-z-]*`);
const CLAUDE_AGENT_SDK_IMPORT_RE = importRe(String.raw`@anthropic-ai/claude-agent-sdk`);
const VERCEL_AI_IMPORT_RE = importRe(String.raw`(?:ai|@ai-sdk/[a-z-]+)`);

type Detector = (deps: ReadonlySet<string>, src: string) => boolean;

const detectMastra: Detector = (deps, src) =>
  hasDep(deps, "@mastra/core", "mastra") || MASTRA_IMPORT_RE.test(src);

const detectLanggraph: Detector = (deps, src) =>
  hasScopedDep(deps, "@langchain/langgraph") || LANGGRAPH_IMPORT_RE.test(src);

// langchain !== langgraph: `.invoke()` on a Runnable is a different shape than
// driving a compiled StateGraph with `{messages}` state + a thread_id.
const detectLangchain: Detector = (deps, src) =>
  hasDep(deps, "langchain") || hasScopedDep(deps, "@langchain/") || LANGCHAIN_IMPORT_RE.test(src);

const detectOpenaiAgents: Detector = (deps, src) =>
  hasScopedDep(deps, "@openai/agents") || OPENAI_AGENTS_IMPORT_RE.test(src);

const detectClaudeAgentSdk: Detector = (deps, src) =>
  hasDep(deps, "@anthropic-ai/claude-agent-sdk") || CLAUDE_AGENT_SDK_IMPORT_RE.test(src);

const detectVercelAi: Detector = (deps, src) =>
  hasDep(deps, "ai") || hasScopedDep(deps, "@ai-sdk/") || VERCEL_AI_IMPORT_RE.test(src);

/** Ordered by priority — most specific first, exactly like Python's tuple. */
const DETECTORS: readonly (readonly [string, Detector])[] = [
  ["mastra", detectMastra],
  ["langgraph", detectLanggraph],
  ["langchain", detectLangchain],
  ["openai-agents", detectOpenaiAgents],
  ["claude-agent-sdk", detectClaudeAgentSdk],
  ["vercel-ai", detectVercelAi],
];

/**
 * Every name {@link detectFrameworks} can return. The adapter table also holds
 * choose-only keys (`anthropic`, `openai`, `custom`) that deliberately have no
 * detector: an `openai` dependency is a client library, not a framework, and
 * `custom` is the fallback. The detection suite pins the two sets as disjoint.
 */
export const DETECTABLE_FRAMEWORKS: readonly string[] = DETECTORS.map(([name]) => name);

/**
 * Which detections are *implied* by a stronger one and must be dropped.
 *
 * Deviation from Python, and a necessary one: JS frameworks are layered in a
 * way Python's are not. Every LangGraph project depends on `@langchain/core`,
 * and Mastra agents are configured with `@ai-sdk/*` models. Reporting both
 * would push nearly every real project into the "multiple frameworks detected,
 * pick one" error, which is exactly the trap that error exists to avoid.
 * The more specific framework wins; the substrate is suppressed.
 */
const SUBSUMED_BY: Readonly<Record<string, readonly string[]>> = {
  langchain: ["langgraph"],
  "vercel-ai": ["mastra"],
};

/**
 * Return the detected framework names for the project at `root`, ordered by
 * detector priority.
 *
 * Empty list means nothing was detected and the caller should fall back to
 * `custom`. One entry means an unambiguous match. More than one means the
 * project blends frameworks and the caller should ask the operator to pick.
 *
 * Execution shape mirrors Python: dependency manifests first (the common
 * case — a declared dep is enough), then a streaming source scan for only the
 * detectors that have not fired yet, stopping as soon as all have fired or the
 * file budget is spent.
 */
export function detectFrameworks(root: string): string[] {
  let deps: Set<string>;
  try {
    deps = collectDeps(root);
  } catch {
    // Detection must never block `gjallar init`.
    logger.debug(`init: dependency collection failed under ${root}`);
    return [];
  }

  const fired = new Set<string>();
  for (const [name, fn] of DETECTORS) {
    try {
      if (fn(deps, "")) fired.add(name);
    } catch {
      logger.debug(`init: detector ${name} failed on the deps-only pass`);
    }
  }

  if (fired.size < DETECTORS.length) {
    try {
      for (const path of iterSourceFiles(root)) {
        const raw = safeReadText(path);
        if (raw === null) continue;
        const chunk = stripCommentLines(raw);
        for (const [name, fn] of DETECTORS) {
          if (fired.has(name)) continue;
          try {
            if (fn(deps, chunk)) fired.add(name);
          } catch {
            logger.debug(`init: detector ${name} failed on ${path}`);
          }
        }
        if (fired.size === DETECTORS.length) break;
      }
    } catch {
      // Walk-level failure — keep whatever the manifest pass found.
      logger.debug(`init: source walk failed under ${root}`);
    }
  }

  return DETECTORS.map(([name]) => name).filter((name) => {
    if (!fired.has(name)) return false;
    const stronger = SUBSUMED_BY[name] ?? [];
    return !stronger.some((s) => fired.has(s));
  });
}

/**
 * The Assistants surface of an `openai` client (`client.beta.threads`, ...).
 * OpenAI shut the API down on 2026-08-26, so a match is dead code to report,
 * not a framework to detect.
 */
const ASSISTANTS_API_USAGE_RE = /\bbeta\.(?:threads|assistants)\b/;

/**
 * Every non-comment line under `root` that calls OpenAI's Assistants API.
 *
 * Port of Python's `find_assistants_api_calls`: an `openai` dependency AND
 * `beta.threads` / `beta.assistants` in source, recorded by line so `init` can
 * tell the operator which code is down. Same walk and budget as
 * {@link detectFrameworks}; any failure means "no signal".
 */
export function findAssistantsApiCalls(root: string): AssistantsApiScan {
  let deps: Set<string>;
  try {
    deps = collectDeps(root);
  } catch {
    logger.debug(`init: dependency collection failed under ${root}`);
    return { sites: [], truncated: false };
  }
  if (!deps.has("openai")) return { sites: [], truncated: false };

  const sites: [string, number][] = [];
  let truncated = false;
  try {
    let index = 0;
    // One file past the budget tells "stopped early" from "read them all".
    for (const path of iterSourceFiles(root, MAX_SOURCE_FILES + 1)) {
      if (index === MAX_SOURCE_FILES) {
        truncated = true;
        break;
      }
      index += 1;
      const text = safeReadText(path);
      if (text === null) continue;
      const rel = relative(root, path).split(sep).join("/");
      text.split("\n").forEach((line, i) => {
        if (!isCommentLine(line) && ASSISTANTS_API_USAGE_RE.test(line)) sites.push([rel, i + 1]);
      });
    }
  } catch {
    // Detection must never block `gjallar init`: keep what was found so far.
    logger.debug(`init: assistants scan failed under ${root}`);
  }
  return { sites, truncated };
}

// ---------------------------------------------------------------------------
// Workspace / monorepo detection
// ---------------------------------------------------------------------------

/**
 * Files whose presence at a directory's top level signals "this is an agent
 * project root" (as opposed to a workspace *containing* agent projects, or a
 * plain `scripts/` / `tests/` directory).
 */
const AGENT_PROJECT_MARKERS: readonly string[] = [
  "package.json",
  "index.js",
  "index.mjs",
  "index.ts",
  "main.js",
  "main.ts",
  "agent.js",
  "agent.ts",
  "gjallar_deploy.js",
  "gjallar_deploy.mjs",
  "gjallar_deploy.ts",
  "gjallar_deploy.mts",
];

function looksLikeAgentProject(dir: string): boolean {
  for (const marker of AGENT_PROJECT_MARKERS) {
    try {
      statSync(join(dir, marker));
      return true;
    } catch {
      // missing / unreadable — try the next marker
    }
  }
  return false;
}

export interface WorkspaceSubproject {
  /** Directory name, relative to the workspace root. */
  name: string;
  /** Frameworks detected inside that subproject (possibly empty). */
  frameworks: string[];
}

/**
 * Find agent subprojects directly under `root`.
 *
 * An empty list means `root` is not a workspace; a list of two or more means
 * the operator is standing in a monorepo root rather than inside a specific
 * agent, and the CLI should tell them to `cd` into one (the generated
 * adapter has to land next to the code it serves).
 *
 * Bounded: direct children only, vendored and hidden directories skipped.
 */
export function detectWorkspaceSubprojects(root: string): WorkspaceSubproject[] {
  const subprojects: WorkspaceSubproject[] = [];
  const children = safeReadDir(root)
    .filter((e) => e.isDir)
    .map((e) => e.name)
    .sort();

  for (const name of children) {
    if (SKIP_DIRS.has(name) || name.startsWith(".")) continue;
    const dir = join(root, name);
    if (!looksLikeAgentProject(dir)) continue;
    let frameworks: string[] = [];
    try {
      frameworks = detectFrameworks(dir);
    } catch {
      logger.debug(`init: detectFrameworks failed on ${dir}`);
    }
    subprojects.push({ name, frameworks });
  }
  return subprojects;
}

// ---------------------------------------------------------------------------
// Project shape — language, module system, package manager
// ---------------------------------------------------------------------------

export type ProjectLang = "js" | "ts";
export type ModuleKind = "esm" | "cjs";
export type PackageManager = "npm" | "pnpm" | "yarn" | "bun";
export type AdapterExtension = ".js" | ".mjs" | ".ts" | ".mts";

/**
 * The adapter's extension for a project's language and module system.
 *
 * The templates are ESM (that is what the SDK ships). Under `"type": "module"`
 * the plain extension is ESM. In a CommonJS package it is not: Node, tsx, and
 * tsc under `node16` / `nodenext` read a `.js` or `.ts` file there as
 * CommonJS, where the template's `import`, top-level `await` and
 * `import.meta` fail. `.mjs` / `.mts` are ESM whatever the package `type`.
 */
export function adapterExtension(lang: ProjectLang, moduleKind: ModuleKind): AdapterExtension {
  if (moduleKind === "esm") return lang === "ts" ? ".ts" : ".js";
  return lang === "ts" ? ".mts" : ".mjs";
}

export interface ProjectProfile {
  root: string;
  /** TypeScript project (tsconfig.json or a declared `typescript` dep). */
  lang: ProjectLang;
  /** `"esm"` when package.json declares `"type": "module"`. */
  moduleKind: ModuleKind;
  /** Extension for the emitted adapter — see {@link adapterExtension}. */
  ext: AdapterExtension;
  packageManager: PackageManager;
  /** Package names declared by the ROOT manifest (deps + devDeps). */
  deps: ReadonlySet<string>;
  /** `gjallar-sdk` already declared as a dependency. */
  hasSdkDep: boolean;
  /** `name` / `description` from package.json — used as metadata defaults. */
  packageName: string | null;
  packageDescription: string | null;
}

function detectPackageManager(root: string, manifest: Record<string, unknown> | null): PackageManager {
  const declared = manifest?.["packageManager"];
  if (typeof declared === "string") {
    const head = declared.split("@")[0];
    if (head === "pnpm" || head === "yarn" || head === "bun" || head === "npm") return head;
  }
  const lockfiles: readonly (readonly [string, PackageManager])[] = [
    ["pnpm-lock.yaml", "pnpm"],
    ["yarn.lock", "yarn"],
    ["bun.lockb", "bun"],
    ["bun.lock", "bun"],
    ["package-lock.json", "npm"],
  ];
  for (const [file, pm] of lockfiles) {
    try {
      statSync(join(root, file));
      return pm;
    } catch {
      // not this one
    }
  }
  return "npm";
}

function exists(path: string): boolean {
  try {
    statSync(path);
    return true;
  } catch {
    return false;
  }
}

function stringField(manifest: Record<string, unknown> | null, key: string): string | null {
  const value = manifest?.[key];
  return typeof value === "string" && value.trim() !== "" ? value : null;
}

/**
 * Inspect the *root* manifest only (unlike {@link detectFrameworks}, which
 * walks subdirectories): the adapter is written here, so it must match this
 * directory's language, module system and package manager.
 */
export function inspectProject(root: string): ProjectProfile {
  const manifest = readPackageJson(join(root, "package.json"));
  const deps = manifest === null ? new Set<string>() : declaredDeps(manifest);

  const lang: ProjectLang =
    exists(join(root, "tsconfig.json")) || deps.has("typescript") ? "ts" : "js";
  const moduleKind: ModuleKind = manifest?.["type"] === "module" ? "esm" : "cjs";

  return {
    root,
    lang,
    moduleKind,
    ext: adapterExtension(lang, moduleKind),
    packageManager: detectPackageManager(root, manifest),
    deps,
    hasSdkDep: deps.has("gjallar-sdk"),
    packageName: stringField(manifest, "name"),
    packageDescription: stringField(manifest, "description"),
  };
}
