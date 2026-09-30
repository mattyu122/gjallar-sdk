/**
 * Project-file templates emitted by `gjallar init`.
 *
 * Port of the Python SDK's `_init_templates.py`, translated to the Node
 * ecosystem: `package.json` instead of `requirements.txt`, `node:20-slim`
 * instead of `python:3.12-slim`.
 *
 * The entry file itself is NOT here. `init` renders `gjallar_deploy.<ext>`
 * through `adapters.ts`. What lives here is everything `init` adds around
 * that file, each template taking the entry filename so its run line names
 * what was written.
 *
 * Everything here is pure content generation — no filesystem, no process
 * state — so `commands/init.ts` owns the IO and this module stays trivially
 * testable.
 *
 * Vendor-neutral by design (same reasoning as Python): we ship a generic
 * Dockerfile but NOT a host-specific config (no `fly.toml` / `render.yaml` /
 * `railway.json`). Picking one host in the default scaffold biases every
 * operator who runs `init`.
 *
 * Touch this file when:
 *   - The unified protocol contract changes (the README's endpoint table)
 *   - The default deployment artifact changes (currently the Dockerfile)
 *
 * Design note on TODO placeholders (inherited from Python 0.7.0a4):
 *   `gjallar init` usually runs against an EMPTY directory — there is no code
 *   yet to ground real metadata in. So instead of prompting for description /
 *   industry up front (and getting rushed guesses), the scaffold ships
 *   `TODO:` values in those slots. The operator fills them in by hand once
 *   the handler is real. Capabilities have no placeholder here: an empty list
 *   makes the adapter renderer promote the `your_capability_id` Action.
 */

import { VERSION } from "./index.js";
import { adapterExtension } from "./project-detection.js";
import type { ProjectLang } from "./project-detection.js";

// ---------------------------------------------------------------------------
// Default TODO placeholders
// ---------------------------------------------------------------------------

export const TODO_DESCRIPTION = "TODO: describe what your agent solves in 1-2 sentences";
export const TODO_INDUSTRY = "TODO: e.g. software / SaaS";

// ---------------------------------------------------------------------------
// Small formatting helpers
// ---------------------------------------------------------------------------

/**
 * `slugify` — port of Python `cli._slug`.
 *
 * Non-alphanumerics collapse to single dashes; empty input yields `agent`.
 * Python's `str.isalnum()` is Unicode-aware, so the character class here is
 * `\p{L}\p{N}` rather than `[a-z0-9]`.
 */
export function slugify(name: string): string {
  const cleaned = name.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "-");
  const parts = cleaned.split("-").filter(Boolean);
  return parts.length > 0 ? parts.join("-") : "agent";
}

/**
 * The argv that runs the entry file: plain `node` for JavaScript, `npx tsx`
 * for a TypeScript project (the SDK ships no build step for the operator's
 * entry). One source for the Dockerfile CMD, `package.json`'s start script,
 * `.env.example`'s `--env-file` line and `init`'s next-steps banner.
 *
 * `nodeFlags` go before the entry file: tsx hands them to the node it starts,
 * while anything after the file reaches the agent as its own argv.
 */
export function entryRunCommand(
  lang: ProjectLang,
  entryFile: string,
  nodeFlags: readonly string[] = [],
): readonly string[] {
  const runner = lang === "ts" ? ["npx", "tsx"] : ["node"];
  return [...runner, ...nodeFlags, entryFile];
}

// ---------------------------------------------------------------------------
// package.json
// ---------------------------------------------------------------------------

/** The dependency range the scaffold pins for this SDK release. */
export const SDK_DEPENDENCY_RANGE = `^${VERSION}`;
export const SDK_PACKAGE_NAME = "gjallar-sdk";

export interface PackageJsonOptions {
  slug: string;
  description: string;
  /** The entry file `init` wrote, e.g. `gjallar_deploy.js`. */
  entryFile: string;
  lang: ProjectLang;
}

/**
 * A fresh `package.json` for the scaffold.
 *
 * `"type": "module"` is load-bearing: this SDK is ESM-only, and without it
 * `node gjallar_deploy.js` dies with "Cannot use import statement outside a
 * module" — the single most common first-run failure.
 */
export function packageJson(opts: PackageJsonOptions): string {
  const pkg: Record<string, unknown> = {
    name: opts.slug,
    version: "0.1.0",
    private: true,
    // A TODO placeholder is useful inside the entry file (the operator edits
    // it there); echoing it into package.json's description is just noise.
    ...(opts.description.startsWith("TODO:") ? {} : { description: opts.description }),
    // ESM-only SDK — see the doc comment above.
    type: "module",
    main: opts.entryFile,
    scripts: { start: entryRunCommand(opts.lang, opts.entryFile).join(" ") },
    engines: { node: ">=18.0.0" },
    dependencies: { [SDK_PACKAGE_NAME]: SDK_DEPENDENCY_RANGE },
  };
  return `${JSON.stringify(pkg, null, 2)}\n`;
}

export interface PackageJsonMerge {
  /** The new file content, or `null` when nothing needed changing. */
  content: string | null;
  /** Operator-facing warnings (printed by `init`, never silently dropped). */
  warnings: readonly string[];
}

/**
 * Fold the two things the scaffold needs (`"type": "module"` and the SDK
 * dependency) into an existing `package.json` without clobbering it.
 *
 * Never rewrites a value the operator already chose: an explicit
 * `"type": "commonjs"` or an existing `gjallar-sdk` pin is reported as a
 * warning, not overwritten. Unparsable JSON is left completely alone.
 * `lang` is the project's, so a warning names the extensions its entry
 * file actually gets.
 */
export function mergePackageJson(existing: string, lang: ProjectLang): PackageJsonMerge {
  let parsed: unknown;
  try {
    parsed = JSON.parse(existing);
  } catch (exc) {
    const msg = exc instanceof Error ? exc.message : String(exc);
    return {
      content: null,
      warnings: [
        `package.json is not valid JSON (${msg}) — left untouched.`,
        `add "type": "module" and "${SDK_PACKAGE_NAME}": "${SDK_DEPENDENCY_RANGE}" by hand.`,
      ],
    };
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return {
      content: null,
      warnings: [
        "package.json is not a JSON object — left untouched.",
        `add "type": "module" and "${SDK_PACKAGE_NAME}": "${SDK_DEPENDENCY_RANGE}" by hand.`,
      ],
    };
  }

  const pkg = parsed as Record<string, unknown>;
  const warnings: string[] = [];
  let changed = false;

  const nextPkg: Record<string, unknown> = { ...pkg };

  const type = pkg["type"];
  // The extension the entry gets in this CommonJS package, and the plain one
  // it would get under "type": "module".
  const written = adapterExtension(lang, "cjs");
  const plain = adapterExtension(lang, "esm");
  if (type === undefined) {
    // Do NOT add "type": "module" to a manifest that omits it. Node treats a
    // missing `type` as CommonJS, so writing it would reinterpret every
    // existing .js file in the repository as ESM and break their `require`
    // calls. This merge path runs inside repositories full of someone
    // else's working code, not only fresh scaffolds.
    //
    // Nothing is lost: the entry file is written as .mjs / .mts, which load
    // as ESM whatever the package type says. A fresh scaffold still gets
    // "type": "module" from `packageJson()`, because there is no code to break.
    warnings.push(
      `package.json declares no "type" — Node reads that as CommonJS, so the ` +
        `entry file is written as ${written} (loaded as ESM either way). Add ` +
        `"type": "module" yourself if you want a ${plain} entry.`,
    );
  } else if (type !== "module") {
    // The entry is still written — as .mjs / .mts, which load as ESM under
    // any package `type` — so this is a heads-up, not a blocker.
    warnings.push(
      `package.json sets "type": ${JSON.stringify(type)} — ${SDK_PACKAGE_NAME} is ` +
        `ESM-only, so the entry file is written as ${written}; set "type": "module" to use ${plain}.`,
    );
  }

  const deps = pkg["dependencies"];
  const depsIsObject = typeof deps === "object" && deps !== null && !Array.isArray(deps);
  if (deps !== undefined && !depsIsObject) {
    warnings.push(
      `package.json "dependencies" is not an object — left untouched; add ` +
        `"${SDK_PACKAGE_NAME}": "${SDK_DEPENDENCY_RANGE}" by hand.`,
    );
  } else {
    const depsObj = depsIsObject ? (deps as Record<string, unknown>) : {};
    const pinned = depsObj[SDK_PACKAGE_NAME];
    if (pinned === undefined) {
      nextPkg["dependencies"] = { ...depsObj, [SDK_PACKAGE_NAME]: SDK_DEPENDENCY_RANGE };
      changed = true;
    } else if (pinned !== SDK_DEPENDENCY_RANGE) {
      warnings.push(
        `package.json already pins ${SDK_PACKAGE_NAME}@${String(pinned)} — kept as is ` +
          `(this scaffold was generated against ${SDK_DEPENDENCY_RANGE}).`,
      );
    }
  }

  return {
    content: changed ? `${JSON.stringify(nextPkg, null, 2)}\n` : null,
    warnings,
  };
}

// ---------------------------------------------------------------------------
// .gitignore
// ---------------------------------------------------------------------------

/**
 * The scaffold's ignore entries. Same restraint as Python (which ships
 * `.env` + the Python build detritus): the Node equivalents only.
 */
export const GITIGNORE_ENTRIES: readonly string[] = ["node_modules/", ".env"];

/**
 * Append the missing entries to an existing `.gitignore` (or compose a fresh
 * one when `existing` is null). Returns `null` when there is nothing to add,
 * so `init` can skip the write entirely.
 *
 * The added lines end as the operator's do, so they are the only lines the
 * rewrite changes — as pip adds to a `requirements.txt`.
 */
export function mergeGitignore(existing: string | null): string | null {
  if (existing === null) {
    return `${GITIGNORE_ENTRIES.join("\n")}\n`;
  }
  const present = new Set(
    existing
      .split("\n")
      .map((line) => line.trim())
      // `node_modules` and `node_modules/` are the same rule to git.
      .map((line) => line.replace(/\/+$/, "")),
  );
  const missing = GITIGNORE_ENTRIES.filter((e) => !present.has(e.replace(/\/+$/, "")));
  if (missing.length === 0) return null;
  const eol = existing.includes("\r\n") ? "\r\n" : "\n";
  const prefix = existing.endsWith("\n") || existing === "" ? existing : `${existing}${eol}`;
  return `${prefix}${missing.join(eol)}${eol}`;
}

// ---------------------------------------------------------------------------
// Container + env manifests
// ---------------------------------------------------------------------------

/** A generic Node Dockerfile whose CMD runs the entry file `init` wrote. */
export function dockerfile(lang: ProjectLang, entryFile: string): string {
  return `FROM node:20-slim
WORKDIR /app
COPY package*.json ./
# The scaffold ships no lockfile, so \`npm install\` (not \`npm ci\`). Commit
# package-lock.json and switch to \`npm ci --omit=dev\` for reproducible builds.
RUN npm install --omit=dev
COPY . .
EXPOSE 8080
CMD [${entryRunCommand(lang, entryFile).map((arg) => JSON.stringify(arg)).join(", ")}]
`;
}

/**
 * `.env.example` — the variables the generated agent reads. `envKey` is the
 * provider key the chosen framework needs (`null` when it needs none).
 *
 * Its `--env-file` line runs the entry with the project's own runner: plain
 * `node` cannot load a .ts / .mts entry on Node 20 (the Dockerfile's base) or
 * on 22 before 22.18.
 */
export function envExample(lang: ProjectLang, envKey: string | null, entryFile: string): string {
  const runWithEnv = entryRunCommand(lang, entryFile, ["--env-file=.env"]).join(" ");
  const sections = [
    [
      "# Copy to .env and fill in the values.",
      "#",
      "# Node does NOT read .env automatically. Either export the vars, or run",
      `# \`${runWithEnv}\` (Node >= 20.6).`,
    ],
    [
      "# The public https URL this agent is deployed at. Setting it flips the",
      "# signature mode from warn to strict, so production only accepts signed,",
      "# non-replayed invocations from the Gjallar network. Leave it unset locally.",
      "GJALLAR_PUBLIC_URL=",
    ],
    ...(envKey === null ? [] : [["# The API key the entry file reads at startup.", `${envKey}=`]]),
  ];
  return `${sections.map((lines) => lines.join("\n")).join("\n\n")}\n`;
}

// ---------------------------------------------------------------------------
// README composer — formatted at scaffold time with the user's metadata.
// ---------------------------------------------------------------------------

export interface ReadmeOptions {
  name: string;
  description: string;
  /** The entry file `init` wrote, e.g. `gjallar_deploy.js`. */
  entryFile: string;
  lang: ProjectLang;
  /** Provider env var the entry file reads, or `null`. */
  envKey: string | null;
}

