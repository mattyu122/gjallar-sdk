/**
 * The two things `gjallar init` takes from here: which adapter template to
 * use, and how to install the packages that template imports.
 *
 * `resolveFramework` checks an explicit `--framework`; without one it refuses
 * a workspace root and otherwise detects the framework from the project. It
 * ports pip's `_validate_framework_flag` and `_auto_detect_framework` (see
 * `../src/gjallar/cli.py`). `installCommand` spells the install line for the
 * project's own package manager. `init.ts` owns the command, the project files
 * and the next-steps banner that prints that line.
 *
 * This file was `wrap.ts`, home of `gjallar wrap` until 0.22.0 folded that
 * command into `init`; 0.23.0 removed the name and renamed the file. What
 * remains is the part `init` uses.
 *
 * Deviation from Python, deliberate: **the framework's packages are not
 * written into the dependency file.** Python appends them to
 * `requirements.txt`. `init` adds only this SDK to `package.json`, whose range
 * it knows; writing in someone else's package means inventing a semver range
 * for it, so the next steps print the install command and let the package
 * manager choose one.
 */

import {
  CHOOSE_ONLY_FRAMEWORKS,
  PYTHON_ONLY_FRAMEWORKS,
  SUPPORTED_FRAMEWORKS,
  isSupportedFramework,
} from "../adapters.js";
import type { FrameworkId } from "../adapters.js";
import {
  RETIRED_FRAMEWORKS,
  assistantsApiError,
  assistantsApiWarning,
  retiredFrameworkError,
} from "../retired-frameworks.js";
import {
  detectFrameworks,
  detectWorkspaceSubprojects,
  findAssistantsApiCalls,
} from "../project-detection.js";
import type { ProjectProfile, WorkspaceSubproject } from "../project-detection.js";

const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

const FRAMEWORK_CHOICES = SUPPORTED_FRAMEWORKS.join("|");

/** Print a pre-formatted block between blank lines. */
function printLines(lines: readonly string[]): void {
  print();
  for (const line of lines) print(line);
  print();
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
 * Check a framework key the operator typed, from `--framework` or the init
 * prompt, and print why it is refused: retired, Python-only, or unknown.
 * Returns the key, or 1. Port of Python's `_validate_framework_flag`, which
 * serves both paths the same way.
 */
export function validateFrameworkKey(requested: string): FrameworkId | number {
  const key = requested.toLowerCase();
  if (RETIRED_FRAMEWORKS.has(key)) {
    printLines(retiredFrameworkError(key));
    return 1;
  }
  // An own-property check: a plain-object lookup would also match inherited
  // names such as "constructor" and call them Python frameworks.
  if (Object.prototype.hasOwnProperty.call(PYTHON_ONLY_FRAMEWORKS, key)) {
    printPythonFrameworkError(key, PYTHON_ONLY_FRAMEWORKS[key] as string);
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

/**
 * Decide which adapter template to use.
 *
 * `requested` is the `--framework` value (any table key, case-insensitive).
 * Without one, the project at `root` is inspected. Returns:
 *
 *   - a framework id when one was requested or unambiguously detected;
 *   - `null` when nothing was requested and nothing was detected — the caller
 *     picks its own fallback (`init` asks);
 *   - an exit code when we refuse to guess: unknown or retired name,
 *     workspace root, several frameworks detected at once, or a project whose
 *     only agent calls the retired Assistants API.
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

  if (requested) return validateFrameworkKey(requested);

  const detected = detectFrameworks(root).filter(
    (name): name is FrameworkId => isSupportedFramework(name) && !CHOOSE_ONLY_FRAMEWORKS.has(name),
  );
  const deadCalls = findAssistantsApiCalls(root);
  if (deadCalls.sites.length > 0 && detected.length === 0) {
    // The only agent here calls an API OpenAI removed. Falling through to
    // the framework prompt would scaffold a template around code that is
    // already down, and hide that.
    printLines(assistantsApiError(deadCalls));
    return 1;
  }
  if (deadCalls.sites.length > 0) printLines(assistantsApiWarning(deadCalls));
  if (detected.length === 1) {
    const only = detected[0] as FrameworkId;
    print(`  detected: ${only}`);
    print(`  (override with: gjallar init --framework ${[...SUPPORTED_FRAMEWORKS].sort().join("|")})`);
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
// Install command
// ---------------------------------------------------------------------------

/** `npm install a b` / `pnpm add a b` — the project's own package manager. */
export function installCommand(profile: ProjectProfile, packages: readonly string[]): string {
  const verb = profile.packageManager === "npm" ? "install" : "add";
  return `${profile.packageManager} ${verb} ${packages.join(" ")}`;
}
