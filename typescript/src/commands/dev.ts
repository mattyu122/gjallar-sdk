/**
 * `gjallar dev` subcommand — runs the user's agent entry script locally.
 *
 * Port of the Python SDK's `_dev_cmd.py`, which shells out to
 * `subprocess.call([sys.executable, entry])`. The Node equivalent is
 * `spawn(process.execPath, [entry])`: the same interpreter that is running
 * the CLI runs the agent, so `gjallar dev` can never launch the agent under
 * a different Node than the one the developer installed the SDK with.
 *
 * stdio is inherited — the agent is a long-lived foreground server and the
 * developer needs to see its startup banner, its logs, and Ctrl-C it.
 */

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { constants as osConstants } from "node:os";
import { resolve } from "node:path";

/** Node's conventional agent entry file (Python's is `main.py`). */
export const DEFAULT_DEV_ENTRY = "main.js";

/**
 * Other entry names this SDK knows about — `resolveSpecs()` in `cli.ts`
 * auto-imports exactly these, and `gjallar init` / `gjallar wrap` emit them.
 * Used only to upgrade the not-found error into a specific suggestion.
 */
const KNOWN_ENTRY_CANDIDATES: readonly string[] = [
  "main.js",
  "main.mjs",
  "main.cjs",
  "gjallar_deploy.js",
  "agent.js",
];

const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

/**
 * Shell convention for "killed by a signal": 128 + signal number. Python's
 * `subprocess.call` returns `-signum` instead, which is not a valid process
 * exit code on any platform, so this is a deliberate ecosystem adaptation.
 */
function exitCodeForSignal(signal: NodeJS.Signals): number {
  const num: unknown = osConstants.signals[signal];
  return typeof num === "number" ? 128 + num : 1;
}

/** First known entry file that actually exists and isn't the one we tried. */
function findAlternateEntry(attempted: string): string | undefined {
  return KNOWN_ENTRY_CANDIDATES.find((name) => name !== attempted && existsSync(name));
}

function printEntryNotFound(entry: string): void {
  print(
    `  error: ${entry} not found.\n` +
      `  run \`gjallar init\` first, or pass --entry path/to/${DEFAULT_DEV_ENTRY}.`,
  );
  const alternate = findAlternateEntry(entry);
  if (alternate !== undefined) {
    print(`  hint: found ${alternate} here — try \`gjallar dev --entry ${alternate}\`.`);
  }
}

/**
 * Run `node <entry>` to completion and resolve with its exit code.
 *
 * The entry is resolved to an absolute path before it reaches argv: a
 * relative name beginning with `-` would otherwise be swallowed by Node as
 * an interpreter flag. `shell: false` (the default, stated for the reader)
 * keeps a path like `main.js; rm -rf .` from ever reaching a shell.
 */
function runEntry(entry: string): Promise<number> {
  return new Promise<number>((done) => {
    const child = spawn(process.execPath, [resolve(entry)], {
      stdio: "inherit",
      shell: false,
    });

    child.once("error", (err: Error) => {
      print(`  error: failed to start \`node ${entry}\`: ${err.message}`);
      done(1);
    });

    child.once("close", (code: number | null, signal: NodeJS.Signals | null) => {
      if (code !== null) {
        done(code);
        return;
      }
      done(signal === null ? 1 : exitCodeForSignal(signal));
    });
  });
}

export interface DevArgs {
  /** Entry script to run, relative to cwd. Defaults to `main.js`. */
  entry?: string | null;
}

/** Exec the user's agent entry script in the current directory. */
export async function cmdDev(args: DevArgs = {}): Promise<number> {
  const entry = args.entry ?? DEFAULT_DEV_ENTRY;
  if (!existsSync(entry)) {
    printEntryNotFound(entry);
    return 1;
  }
  return runEntry(entry);
}
