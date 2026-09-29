/**
 * The scaffolding pieces `gjallar init` is built from.
 *
 * Port of the Python SDK's `cmd_init` helpers (see `../src/gjallar/cli.py`),
 * retargeted at the Node ecosystem. This file was `wrap.ts` and backed a second
 * command of that name; 0.23.0 removed the command and kept the machinery,
 * which `init` had already been sharing.
 *
 * What lives here: the workspace check, framework resolution, metadata
 * collection and the install-command helper — everything `init` needs before
 * it renders. `init.ts` owns the command itself and the project files.
 *
 * Deviation from Python, deliberate: **no dependency file is edited.** Python
 * appends to `requirements.txt` when one exists. Hand-editing `package.json`
 * means inventing a semver range and desynchronising the lockfile, so we print
 * the exact install command for the project's package manager instead.
 */

import { mkdirSync, renameSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

import {
  ADAPTER_BASENAME,
  ADAPTER_TEMPLATES,
  CHOOSE_ONLY_FRAMEWORKS,
  PYTHON_ONLY_FRAMEWORKS,
  SUPPORTED_FRAMEWORKS,
  isSupportedFramework,
  renderAdapter,
} from "../adapters.js";
import type { FrameworkId } from "../adapters.js";
import { entryRunCommand } from "../templates.js";
import {
  detectFrameworks,
  detectWorkspaceSubprojects,
  inspectProject,
} from "../project-detection.js";
import type { ProjectProfile, WorkspaceSubproject } from "../project-detection.js";

const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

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

function printWorkspaceError(
  subprojects: readonly WorkspaceSubproject[],
): void {
  print();
  print("  error: this looks like a workspace, not a single agent project.");
  print();
  print(`  Found ${subprojects.length} agent project(s) as subdirectories:`);
  for (const { name, frameworks } of subprojects) {
    const label = frameworks.length > 0 ? frameworks.join(", ") : "framework: custom / undetected";
    print(`    - ${name}    (${label})`);
  }
  print();
  print(`  gjallar init needs to run INSIDE the specific agent's directory`);
  print("  (so the generated adapter lands next to the code it serves).");
  print("  Pick one and cd into it first:");
  print();
  print(`    cd ${(subprojects[0] as WorkspaceSubproject).name}`);
  print(`    gjallar init`);
  print();
}

/**
 * Framework names that only exist in the Python SDK. Operators copying a
 * command out of the Python docs get a specific answer rather than a flat
 * "unknown framework" that hides *why* the name is missing.
 */
/**
 * `openai-assistants` was retired from the Python SDK in 0.31.0: OpenAI shut
 * the Assistants API down on 2026-08-26, so an agent built on it fails every
 * task. It used to be listed as Python-only here; sending a Node operator to
 * `pip install` for it would point them at a dead agent. Mirrors the pip
 * `_print_openai_assistants_retired_error`.
 */
function printAssistantsRetiredError(): void {
  print();
  print("  error: --framework openai-assistants was retired in 0.31.0.");
  print();
  print("     OpenAI shut the Assistants API down on 2026-08-26, so an agent");
  print("     built on it fails every task. Migrate to one of:");
  print();
  print("     1. The OpenAI Agents SDK (@openai/agents), OpenAI's successor:");
  print("          gjallar init --framework openai-agents");
  print();
  print("     2. A plain model call, with no agent of your own:");
  print("          gjallar init --framework openai");
  print();
}

function printPythonFrameworkError(
  requested: string,
  pythonName: string,
): void {
  print();
  print(`  error: --framework ${requested} is a Python framework.`);
  print();
  print("     This is the Node SDK (`gjallar-sdk` on npm); it wraps JavaScript");
  print("     agents. Two ways forward:");
  print();
  print("     1. Your agent is Python — use the Python SDK instead:");
  print("          pip install gjallar");
  print(`          gjallar init --framework ${pythonName}`);
  print();
  print("     2. Your agent is JavaScript — pick a JS framework:");
  print(`          gjallar init --framework <${FRAMEWORK_CHOICES}>`);
  print();
}

/**
 * Decide which adapter template to use.
 *
 * `requested` is the `--framework` value (any table key, case-insensitive).
 * Without one, the project at `root` is inspected. Returns:
 *
 *   - a framework id when one was requested or unambiguously detected;
 *   - `null` when nothing was requested and nothing was detected — the caller
 *     picks its own fallback (`init` asks);
 *   - an exit code when we refuse to guess: unknown name, workspace root, or
 *     several frameworks detected at once.
 *
 * Detection never yields a choose-only key (`anthropic`, `openai`, `custom`):
 * those have no detector, and this filters defensively should one ever grow
 * a name that collides.
 */
export function resolveFramework(
  requested: string | null | undefined,
  root: string,
): FrameworkId | number | null {
  // The workspace check runs FIRST so an operator standing in a monorepo root
  // never falls into the "multiple frameworks → pick one" trap, where picking
  // one would not help: the adapter would still land in the wrong directory.
  // Skipped when `--framework` is explicit — they are scripting, or they know.
  if (!requested) {
    const subprojects = detectWorkspaceSubprojects(root);
    if (subprojects.length >= 2) {
      printWorkspaceError(subprojects);
      return 1;
    }
  }

  if (requested) {
    const key = requested.toLowerCase();
    if (key === "openai-assistants") {
      printAssistantsRetiredError();
      return 1;
    }
    const pythonName = PYTHON_ONLY_FRAMEWORKS[key];
    if (pythonName !== undefined) {
      printPythonFrameworkError(key, pythonName);
      return 1;
    }
    if (!isSupportedFramework(key)) {
      print(
        `  error: unknown framework '${key}'. ` +
          `Supported: ${SUPPORTED_FRAMEWORKS.join(", ")}`,
      );
      return 1;
    }
    return key;
  }

  const detected = detectFrameworks(root).filter(
    (name): name is FrameworkId => isSupportedFramework(name) && !CHOOSE_ONLY_FRAMEWORKS.has(name),
  );
  if (detected.length === 1) {
    const only = detected[0] as FrameworkId;
    print(`  detected: ${only}`);
    print(`  (override with: gjallar init --framework <${FRAMEWORK_CHOICES}>)`);
    return only;
  }
  if (detected.length > 1) {
    // Ambiguous — refuse to guess. A real case: one repo holding both a
    // LangGraph and an OpenAI Agents agent.
    print(`  multiple frameworks detected: ${detected.join(", ")}.`);
    print(`  re-run with: gjallar init --framework <${detected.join("|")}>`);
    return 1;
  }
  return null;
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

/** `npm install a b` / `pnpm add a b` — the project's own package manager. */
export function installCommand(profile: ProjectProfile, packages: readonly string[]): string {
  const verb = profile.packageManager === "npm" ? "install" : "add";
  return `${profile.packageManager} ${verb} ${packages.join(" ")}`;
}

function runCommand(profile: ProjectProfile, file: string): string {
  return entryRunCommand(profile.lang, file).join(" ");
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
      "then describe each capability in your customer's words",
  );
  if (missing.length > 0) {
    print(`    ${step++}. ${installCommand(profile, missing)}`);
  }
  print(`    ${step++}. ${runCommand(profile, displayFile)}   (leave it running)`);

  // verify talks to the RUNNING agent over HTTP — it no longer imports the
  // operator's module, so there is nothing to point at and no build ordering
  // to explain. That is the whole benefit of dropping the probe runner.
  print(
    `    ${step++}. npx gjallar verify http://localhost:8080   (check it answers)`,
  );
  print(
    `    ${step++}. deploy with GJALLAR_PUBLIC_URL=<your https url> set in the ` +
      "agent's environment",
  );
  print(
    `    ${step++}. npx gjallar publish <your https url> --email you@biz.com`,
  );
  print();
}

// ---------------------------------------------------------------------------
// Command
// ---------------------------------------------------------------------------

