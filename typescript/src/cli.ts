#!/usr/bin/env node
/**
 * `gjallar` CLI — verify + publish, zero runtime dependencies.
 *
 * Port of the Python SDK's `_verify_cmd.py` and `_publish_cmd.py`:
 *
 *   gjallar verify <url> [--probes] [--probes-from FILE#EXPORT]
 *       Probe a running agent for Gjallar unified-contract compliance.
 *       Mirrors the registration-time probes in
 *       `gjallar-api/app/services/network/registration.py` so a
 *       verify-passing agent is also a registration-passing agent.
 *
 *   gjallar publish <url> --email EMAIL [--business NAME] [--probes-from ...]
 *       Gate on verified probes, then register the agent-app via the public
 *       `POST /api/v1/registry/apply` endpoint (no auth): the server fetches
 *       the agent's card from the URL and verifies it server-side. We run the
 *       SDK probes FIRST so a published agent is one whose actions actually
 *       passed — the harness owns that gate, the developer does not
 *       self-assert it.
 */

import { realpathSync } from "node:fs";
import { pathToFileURL } from "node:url";

import { excLabel, print } from "./cli-shared.js";
import { cmdDev } from "./commands/dev.js";
import { cmdInit } from "./commands/init.js";
import { cmdLogin, cmdLogout } from "./commands/login.js";
import { cmdPublish } from "./commands/publish.js";
import { cmdSpec } from "./commands/spec.js";
import { cmdVerify } from "./commands/verify.js";
import { cmdWrap } from "./commands/wrap.js";

// Re-exported so `import { cmdVerify } from "gjallar-sdk/cli"` and the test
// suite keep working after the commands moved into commands/.
export { cmdVerify } from "./commands/verify.js";
export type { VerifyArgs } from "./commands/verify.js";
export { resolveSpecs } from "./commands/verify.js";
export { cmdPublish, publish } from "./commands/publish.js";
export type { PublishArgs, PublishHttpResponse } from "./commands/publish.js";

// ===========================================================================
// argv parsing + entry point
// ===========================================================================

const USAGE = `usage: gjallar <command> [options]

commands:
  login
      authenticate the CLI against the Gjallar API
      (override the host with $GJALLAR_API_BASE)
  logout
      revoke this CLI's auth token and clear local credentials
  init [--name NAME] [--description TEXT] [--capabilities a,b] [--industry X]
       [--provider claude|openai|custom] [--dir DIR] [--force-new]
      scaffold a NEW agent project
  wrap [--framework NAME] [--name NAME] [--description TEXT]
       [--capabilities a,b] [--industry X] [--out FILE]
       [--dry-run] [--yes] [--force]
      adapter for an EXISTING agent
      (mastra | langgraph | langchain | vercel-ai | openai-agents |
       claude-agent-sdk | custom; auto-detected from package.json)
  dev [--entry FILE]
      run the current agent locally (default entry: main.js)
  verify <url> [--probes] [--probes-from FILE#EXPORT]
      probe a running agent for Gjallar compliance
      (--probes-from implies --probes; export name defaults to "agent")
  spec
      print the Gjallar protocol spec (implement Gjallar in any language)
  publish <url> --email EMAIL [--business NAME] [--probes-from FILE#EXPORT]
      publish a verified agent-app to the network (probe-gated registration)
`;

class UsageError extends Error {}

function parseOptions(
  args: readonly string[],
  spec: {
    booleans: readonly string[];
    values: readonly string[];
    /** How many bare arguments this command takes. Extras are a usage error —
     * argparse rejects them, so silently dropping them would lose the user's
     * intent (e.g. `gjallar init my-agent` throwing away the name). */
    maxPositionals?: number;
  },
): { positionals: string[]; opts: Record<string, string | boolean> } {
  const positionals: string[] = [];
  const opts: Record<string, string | boolean> = {};
  for (let i = 0; i < args.length; i++) {
    const a = args[i] as string;
    if (!a.startsWith("--")) {
      positionals.push(a);
      continue;
    }
    const eq = a.indexOf("=");
    const name = eq === -1 ? a : a.slice(0, eq);
    if (spec.booleans.includes(name)) {
      opts[name] = true;
      continue;
    }
    if (spec.values.includes(name)) {
      if (eq !== -1) {
        opts[name] = a.slice(eq + 1);
        continue;
      }
      const v = args[++i];
      if (v === undefined) throw new UsageError(`argument ${name}: expected one value`);
      opts[name] = v;
      continue;
    }
    throw new UsageError(`unrecognized argument: ${name}`);
  }
  const max = spec.maxPositionals ?? 0;
  if (positionals.length > max) {
    // Same wording and exit code as Python's argparse.
    throw new UsageError(`unrecognized arguments: ${positionals.slice(max).join(" ")}`);
  }
  return { positionals, opts };
}

/** Dispatch `gjallar <command> ...`. Returns the process exit code
 * (2 on usage errors, matching Python's argparse). */
export async function main(argv: readonly string[]): Promise<number> {
  const [cmd, ...rest] = argv;
  try {
    if (cmd === "login") {
      parseOptions(rest, { booleans: [], values: [] }); // reject stray flags
      return await cmdLogin();
    }
    if (cmd === "logout") {
      parseOptions(rest, { booleans: [], values: [] });
      return await cmdLogout();
    }
    if (cmd === "spec") {
      parseOptions(rest, { booleans: [], values: [] });
      return await cmdSpec();
    }
    if (cmd === "dev") {
      const { opts } = parseOptions(rest, { booleans: [], values: ["--entry"] });
      return await cmdDev({
        entry: typeof opts["--entry"] === "string" ? opts["--entry"] : null,
      });
    }
    if (cmd === "init") {
      const { opts } = parseOptions(rest, {
        booleans: ["--force-new"],
        values: ["--name", "--description", "--capabilities", "--industry", "--provider", "--dir"],
      });
      const str = (k: string): string | null =>
        typeof opts[k] === "string" ? (opts[k] as string) : null;
      return await cmdInit({
        name: str("--name"),
        description: str("--description"),
        capabilities: str("--capabilities"),
        industry: str("--industry"),
        provider: str("--provider"),
        dir: str("--dir"),
        forceNew: opts["--force-new"] === true,
      });
    }
    if (cmd === "wrap") {
      const { opts } = parseOptions(rest, {
        booleans: ["--force", "--dry-run", "--yes"],
        values: [
          "--framework", "--name", "--description", "--capabilities",
          "--industry", "--out",
        ],
      });
      const str = (k: string): string | null =>
        typeof opts[k] === "string" ? (opts[k] as string) : null;
      return await cmdWrap({
        framework: str("--framework"),
        name: str("--name"),
        description: str("--description"),
        capabilities: str("--capabilities"),
        industry: str("--industry"),
        out: str("--out"),
        force: opts["--force"] === true,
        dryRun: opts["--dry-run"] === true,
        yes: opts["--yes"] === true,
      });
    }
    if (cmd === "verify") {
      const { positionals, opts } = parseOptions(rest, {
        booleans: ["--probes"],
        values: ["--probes-from"],
        maxPositionals: 1,
      });
      const url = positionals[0];
      if (url === undefined) throw new UsageError("verify: the url argument is required");
      return await cmdVerify({
        url,
        probes: opts["--probes"] === true,
        probesFrom: typeof opts["--probes-from"] === "string" ? opts["--probes-from"] : null,
      });
    }
    if (cmd === "publish") {
      const { positionals, opts } = parseOptions(rest, {
        booleans: [],
        values: ["--email", "--business", "--probes-from"],
        maxPositionals: 1,
      });
      const url = positionals[0];
      if (url === undefined) throw new UsageError("publish: the url argument is required");
      const email = opts["--email"];
      if (typeof email !== "string") throw new UsageError("publish: --email is required");
      return await cmdPublish({
        url,
        email,
        business: typeof opts["--business"] === "string" ? opts["--business"] : null,
        probesFrom: typeof opts["--probes-from"] === "string" ? opts["--probes-from"] : null,
      });
    }
  } catch (exc) {
    if (exc instanceof UsageError) {
      process.stderr.write(`gjallar: error: ${exc.message}\n${USAGE}`);
      return 2;
    }
    process.stderr.write(`gjallar: ${excLabel(exc)}\n`);
    return 1;
  }
  process.stderr.write(USAGE);
  return 2;
}

// Run only when executed as a script (node dist/cli.js / the `gjallar` bin
// symlink) — never on `import`, so the exports stay unit-testable.
const argvPath = process.argv[1];
let isMainModule = false;
if (argvPath !== undefined) {
  try {
    isMainModule = pathToFileURL(realpathSync(argvPath)).href === import.meta.url;
  } catch {
    isMainModule = pathToFileURL(argvPath).href === import.meta.url;
  }
}
if (isMainModule) {
  main(process.argv.slice(2)).then(
    (rc) => {
      process.exitCode = rc;
    },
    (exc: unknown) => {
      process.stderr.write(`gjallar: ${excLabel(exc)}\n`);
      process.exitCode = 1;
    },
  );
}
