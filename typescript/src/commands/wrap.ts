/**
 * `gjallar wrap` — turn an EXISTING JavaScript agent into a Gjallar agent.
 *
 * Port of the Python SDK's `cmd_wrap` (see `../src/gjallar/cli.py`), retargeted
 * at the Node ecosystem. Unlike `init` this never creates a project: it drops a
 * single adapter file next to the operator's code and leaves their agent,
 * Dockerfile, CI and tests exactly as they were.
 *
 * The pipeline mirrors Python's:
 *
 *   1. workspace check — running in a monorepo root is an error with a
 *      "cd into one of these" list, not a framework guess
 *   2. framework resolution — `--framework` beats auto-detection beats `custom`
 *   3. out-path conflict check BEFORE any other work (fail fast)
 *   4. metadata collection (flags → package.json → prompts in a TTY)
 *   5. render + atomic write + the wrap → verify --probes → publish banner
 *
 * Deviations from Python, all deliberate:
 *
 *   - **No hosted analyzer.** Python's wrap uploads project context to an
 *     authenticated LLM endpoint to propose name/description/capabilities.
 *     Here metadata comes from flags, `package.json`, or an interactive
 *     prompt — no auth, no network, no upload of the operator's source.
 *   - **No dependency file is edited.** Python appends to `requirements.txt`
 *     when one exists. Hand-editing `package.json` means inventing a semver
 *     range and desynchronising the lockfile, so we print the exact install
 *     command for the project's package manager instead.
 *   - **No telemetry events.** The npm package has no telemetry surface.
 */

import { mkdirSync, renameSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

import {
  ADAPTER_BASENAME,
  ADAPTER_TEMPLATES,
  PYTHON_ONLY_FRAMEWORKS,
  SUPPORTED_FRAMEWORKS,
  isSupportedFramework,
  renderAdapter,
} from "../adapters.js";
import { ensureLogin } from "../account-gate.js";
import type { FrameworkId } from "../adapters.js";
import {
  detectFrameworks,
  detectWorkspaceSubprojects,
  inspectProject,
} from "../wrap-detection.js";
import type { ProjectProfile, WorkspaceSubproject } from "../wrap-detection.js";

const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

/** Filenames `gjallar verify --probes` / `publish` import without `--probes-from`. */
const AUTO_DISCOVERED = new Set(["main.js", "gjallar_deploy.js", "agent.js"]);

const FRAMEWORK_CHOICES = SUPPORTED_FRAMEWORKS.join("|");

export interface WrapArgs {
  /** `--framework` — skip auto-detection. */
  framework?: string | null;
  /** `--name` / `--description` / `--capabilities` / `--industry`. */
  name?: string | null;
  description?: string | null;
  /** Comma-separated capability ids. */
  capabilities?: string | null;
  industry?: string | null;
  /** `--out` — output path (default `gjallar_deploy.<ext>` in the project). */
  out?: string | null;
  /** `--force` — overwrite the output file if it exists. */
  force?: boolean;
  /** `--dry-run` — print the adapter, write nothing. */
  dryRun?: boolean;
  /** `--yes` — never prompt; take every default. */
  yes?: boolean;
  /** Project root. Defaults to `process.cwd()`. */
  cwd?: string;
  /** Injected prompt, for tests and for hosts that own their own IO. */
  prompt?: (question: string, fallback: string) => Promise<string>;
}

// ---------------------------------------------------------------------------
// Framework resolution
// ---------------------------------------------------------------------------

function printWorkspaceError(subprojects: readonly WorkspaceSubproject[]): void {
  print();
  print("  error: this looks like a workspace, not a single agent project.");
  print();
  print(`  Found ${subprojects.length} agent project(s) as subdirectories:`);
  for (const { name, frameworks } of subprojects) {
    const label = frameworks.length > 0 ? frameworks.join(", ") : "framework: custom / undetected";
    print(`    - ${name}    (${label})`);
  }
  print();
  print("  gjallar wrap needs to run INSIDE the specific agent's directory");
  print("  (so the generated adapter lands next to the code it wraps).");
  print("  Pick one and cd into it first:");
  print();
  print(`    cd ${(subprojects[0] as WorkspaceSubproject).name}`);
  print("    gjallar wrap");
  print();
}

/**
 * Framework names that only exist in the Python SDK. Operators copying a
 * command out of the Python docs get a specific answer rather than a flat
 * "unknown framework" that hides *why* the name is missing.
 */
function printPythonFrameworkError(requested: string, pythonName: string): void {
  print();
  print(`  error: --framework ${requested} is a Python framework.`);
  print();
  print("     This is the Node SDK (`gjallar-sdk` on npm); it wraps JavaScript");
  print("     agents. Two ways forward:");
  print();
  print("     1. Your agent is Python — use the Python SDK instead:");
  print("          pip install gjallar");
  print(`          gjallar wrap --framework ${pythonName}`);
  print();
  print("     2. Your agent is JavaScript — pick a JS framework:");
  print(`          gjallar wrap --framework <${FRAMEWORK_CHOICES}>`);
  print();
}

/**
 * Decide which adapter template to use.
 *
 * Returns the framework id, or an exit code when we refuse to guess (unknown
 * name, workspace root, or several frameworks detected at once).
 */
function resolveFramework(args: WrapArgs, root: string): FrameworkId | number {
  // The workspace check runs FIRST so an operator standing in a monorepo root
  // never falls into the "multiple frameworks → pick one" trap, where picking
  // one would not help: the adapter would still land in the wrong directory.
  // Skipped when `--framework` is explicit — they are scripting, or they know.
  if (!args.framework) {
    const subprojects = detectWorkspaceSubprojects(root);
    if (subprojects.length >= 2) {
      printWorkspaceError(subprojects);
      return 1;
    }
  }

  if (args.framework) {
    const requested = args.framework.toLowerCase();
    const pythonName = PYTHON_ONLY_FRAMEWORKS[requested];
    if (pythonName !== undefined) {
      printPythonFrameworkError(requested, pythonName);
      return 1;
    }
    if (!isSupportedFramework(requested)) {
      print(
        `  error: unknown framework '${requested}'. ` +
          `Supported: ${SUPPORTED_FRAMEWORKS.join(", ")}`,
      );
      return 1;
    }
    return requested;
  }

  const detected = detectFrameworks(root);
  if (detected.length === 1) {
    const only = detected[0] as string;
    // Detection names come from the same registry the templates do, so this
    // is defensive only.
    if (!isSupportedFramework(only)) return "custom";
    print(`  detected: ${only}`);
    print(`  (override with: gjallar wrap --framework <${FRAMEWORK_CHOICES}>)`);
    return only;
  }
  if (detected.length > 1) {
    // Ambiguous — refuse to guess. A real case: one repo holding both a
    // LangGraph and an OpenAI Agents agent.
    print(`  multiple frameworks detected: ${detected.join(", ")}.`);
    print(`  re-run with: gjallar wrap --framework <${detected.join("|")}>`);
    return 1;
  }
  print("  no framework auto-detected — using 'custom' (blank stub).");
  print(`  override with: gjallar wrap --framework <${FRAMEWORK_CHOICES}>`);
  return "custom";
}

// ---------------------------------------------------------------------------
// Metadata
// ---------------------------------------------------------------------------

export interface WrapMetadata {
  name: string;
  description: string;
  capabilities: string[];
  industry: string;
}

/** `@acme/support-agent` → `Support Agent`; a decent default, never a lie. */
function titleFromPackageName(pkg: string | null): string | null {
  if (pkg === null) return null;
  const bare = pkg.includes("/") ? (pkg.split("/").pop() as string) : pkg;
  const words = bare
    .split(/[-_.\s]+/)
    .filter((w) => w !== "")
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1));
  return words.length > 0 ? words.join(" ") : null;
}

function splitCapabilities(raw: string): string[] {
  return raw
    .split(",")
    .map((c) => c.trim())
    .filter((c) => c !== "");
}

async function defaultPrompt(question: string, fallback: string): Promise<string> {
  const { createInterface } = await import("node:readline/promises");
  const rl = createInterface({ input: process.stdin, output: process.stdout });
  try {
    const suffix = fallback === "" ? "" : ` [${fallback}]`;
    const answer = (await rl.question(`  ${question}${suffix}: `)).trim();
    return answer === "" ? fallback : answer;
  } finally {
    rl.close();
  }
}

/**
 * Resolve the card metadata: explicit flags win, then `package.json`, then an
 * interactive prompt. In a non-TTY (CI, pipes) the defaults are taken silently
 * — prompting there would deadlock.
 */
async function collectMetadata(args: WrapArgs, profile: ProjectProfile): Promise<WrapMetadata> {
  const interactive =
    args.yes !== true &&
    (args.prompt !== undefined ||
      (process.stdin.isTTY === true && process.stdout.isTTY === true));
  const ask = args.prompt ?? defaultPrompt;

  const nameDefault = titleFromPackageName(profile.packageName) ?? "My Agent";
  const descriptionDefault = profile.packageDescription ?? "";

  const name = args.name ?? (interactive ? await ask("Name", nameDefault) : nameDefault);
  const description =
    args.description ??
    (interactive ? await ask("What do you solve?", descriptionDefault) : descriptionDefault);
  const capabilities =
    args.capabilities != null
      ? splitCapabilities(args.capabilities)
      : interactive
        ? splitCapabilities(await ask("Capabilities (comma-separated)", ""))
        : [];

  return {
    name,
    description,
    capabilities,
    industry: args.industry ?? "general",
  };
}

// ---------------------------------------------------------------------------
// Output
// ---------------------------------------------------------------------------

function fileExists(path: string): boolean {
  try {
    statSync(path);
    return true;
  } catch {
    return false;
  }
}

/** tmp-write + rename, same as Python's `_atomic_write`: a crash mid-write
 * never leaves a truncated adapter where a valid one used to be. */
function atomicWrite(path: string, contents: string): void {
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.tmp`;
  writeFileSync(tmp, contents, "utf8");
  renameSync(tmp, path);
}

function installCommand(profile: ProjectProfile, packages: readonly string[]): string {
  const verb = profile.packageManager === "npm" ? "install" : "add";
  return `${profile.packageManager} ${verb} ${packages.join(" ")}`;
}

function runCommand(profile: ProjectProfile, file: string): string {
  return profile.lang === "ts" ? `npx tsx ${file}` : `node ${file}`;
}

function printNextSteps(opts: {
  outPath: string;
  displayFile: string;
  profile: ProjectProfile;
  framework: FrameworkId;
}): void {
  const { displayFile, profile, framework } = opts;
  const missing = [
    ...(profile.hasSdkDep ? [] : ["gjallar-sdk"]),
    ...ADAPTER_TEMPLATES[framework].packages.filter((p) => !profile.deps.has(p)),
  ];

  print();
  print(`  ✓ wrote ${opts.outPath}`);
  print();
  print("  next:");
  let step = 1;
  print(
    `    ${step++}. open ${displayFile}: point the import at your agent, ` +
      "then make the probe real",
  );
  if (missing.length > 0) {
    print(`    ${step++}. ${installCommand(profile, missing)}`);
  }
  print(`    ${step++}. ${runCommand(profile, displayFile)}   (leave it running)`);

  // `verify --probes` imports the built agent to read its probes. It finds
  // main.js / gjallar_deploy.js / agent.js on its own; anything else (a .mjs
  // adapter, or the compiled output of a .ts one) needs an explicit path.
  const probesFrom =
    profile.lang === "ts"
      ? ` --probes-from ./dist/${ADAPTER_BASENAME}.js`
      : AUTO_DISCOVERED.has(displayFile)
        ? ""
        : ` --probes-from ./${displayFile}`;
  print(
    `    ${step++}. npx gjallar verify http://localhost:8080 --probes${probesFrom}` +
      "   (prove it works)",
  );
  if (profile.lang === "ts") {
    print("       (verify imports the COMPILED adapter — build before verifying)");
  }
  print(
    `    ${step++}. deploy with GJALLAR_PUBLIC_URL=<your https url> set in the ` +
      "agent's environment",
  );
  print(
    `    ${step++}. npx gjallar publish <your https url> --email you@biz.com` +
      `${probesFrom}`,
  );
  print();
}

// ---------------------------------------------------------------------------
// Command
// ---------------------------------------------------------------------------

/**
 * Generate an adapter file that wraps an existing agent as a Gjallar `brain`.
 *
 * Returns the process exit code: 0 on success (including `--dry-run`), 1 when
 * we refuse to write (workspace root, unknown framework, ambiguous detection,
 * existing file without `--force`).
 */
export async function cmdWrap(args: WrapArgs = {}): Promise<number> {
  const root = resolve(args.cwd ?? process.cwd());
  print();
  print("  gjallar wrap — adapter for an existing agent");
  print();

  // `wrap` produces the adapter that gets deployed into the network, so it is
  // account-gated as a whole. `gjallar init`, which only scaffolds an empty
  // project, stays open. See account-gate.ts.
  if (!(await ensureLogin("gjallar wrap"))) return 1;

  const framework = resolveFramework(args, root);
  if (typeof framework === "number") return framework;

  const profile = inspectProject(root);

  // Fail fast on an out-path conflict, before prompting for anything.
  const outPath = args.out != null ? resolve(root, args.out) : join(root, `${ADAPTER_BASENAME}${profile.ext}`);
  const displayFile = args.out ?? `${ADAPTER_BASENAME}${profile.ext}`;
  if (fileExists(outPath) && args.force !== true) {
    // In automation, silently overwriting on a default answer is dangerous;
    // a loud failure tells the operator their script needs `--force`.
    print(`  error: ${outPath} already exists.`);
    print("  pass --force to overwrite, or --out <other-path> to write elsewhere.");
    return 1;
  }

  const metadata = await collectMetadata(args, profile);
  const rendered = renderAdapter(framework, {
    name: metadata.name,
    description: metadata.description,
    industry: metadata.industry,
    capabilities: metadata.capabilities,
    lang: profile.lang,
  });

  if (args.dryRun === true) {
    print();
    print(`  --dry-run: this is what would be written to ${outPath}`);
    print("  ───────────────────────────────────────────────");
    print(rendered.trimEnd());
    print("  ───────────────────────────────────────────────");
    print("  --dry-run: nothing written. Re-run without --dry-run to write it.");
    print();
    return 0;
  }

  atomicWrite(outPath, rendered);
  printNextSteps({ outPath, displayFile, profile, framework });
  return 0;
}
