#!/usr/bin/env node
/**
 * `gjallar` CLI — verify + publish, zero runtime dependencies.
 *
 * Port of the Python SDK's `_verify_cmd.py` and `_publish_cmd.py`:
 *
 *   gjallar verify <url>
 *       Check a running agent against the Gjallar unified contract.
 *       Overlaps the registration-time checks in
 *       `gjallar-api/app/services/network/registration.py`: passing verify
 *       is good evidence for registration, not a guarantee. Registration
 *       also requires a non-empty description and at least one capability,
 *       and checks domain trust.
 *
 *   gjallar publish <url> --email EMAIL [--business NAME]
 *       Register the agent via `POST /api/v1/registry/apply` with the
 *       capabilities its card declares. Those are the operator's own claim,
 *       shown to people as their claim; the network does not verify them.
 *       The `--probes` gate this command used to run was removed in 0.20.0.
 */

import { realpathSync } from "node:fs";
import { pathToFileURL } from "node:url";

import { excLabel, print } from "./cli-shared.js";
import { cmdInit } from "./commands/init.js";
import { cmdLogin, cmdLogout } from "./commands/login.js";
import { cmdPublish } from "./commands/publish.js";
import { cmdSpec } from "./commands/spec.js";
import { cmdSkill } from "./commands/skill.js";
import type { SkillTarget } from "./commands/skill.js";
import { cmdVerify } from "./commands/verify.js";

// Re-exported so `import { cmdVerify } from "gjallar-sdk/cli"` and the test
// suite keep working after the commands moved into commands/.
export { cmdVerify } from "./commands/verify.js";
export type { VerifyArgs } from "./commands/verify.js";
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
       [--framework NAME] [--dir DIR] [--force-new] [--out FILE]
       [--force] [--dry-run]
      scaffold an agent: gjallar_deploy, plus package.json, Dockerfile,
      .env.example and .gitignore where they are missing. Additive — an
      existing file is never overwritten without --force, so this is also
      how you add Gjallar to an agent you already have.
      (mastra | langgraph | langchain | vercel-ai | openai-agents |
       claude-agent-sdk | anthropic | openai | custom; frameworks are
       auto-detected from package.json, the last three must be chosen.
       --provider claude|openai|custom is a deprecated alias for --framework.)
  verify <url>
      check a running agent for Gjallar compliance
  spec
      print the Gjallar protocol spec (implement Gjallar in any language)
  skill install [--global] [--dir DIR] [--only claude|codex]
      write the gjallar-agent skill where Claude Code (.claude/skills) and
      Codex (.agents/skills) look — in the project, or with --global in
      your home directory. gjallar init writes it too.
  skill show
      print the skill, for a tool that takes a pasted prompt
  publish <url> --email EMAIL [--business NAME] [--republish]
      register the agent with the capabilities it declares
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
    // argparse's word, which is plural even for one.
    throw new UsageError(`unrecognized arguments: ${name}`);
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
    if (cmd === "skill") {
      const { positionals, opts } = parseOptions(rest, {
        booleans: ["--global"],
        values: ["--dir", "--only"],
        maxPositionals: 1,
      });
      const action = positionals[0];
      if (action !== "install" && action !== "show") {
        throw new UsageError("skill: expected 'install' or 'show'");
      }
      const only = opts["--only"];
      if (only !== undefined && only !== "claude" && only !== "codex") {
        throw new UsageError("skill: --only takes claude or codex");
      }
      return await cmdSkill({
        action,
        global: opts["--global"] === true,
        dir: typeof opts["--dir"] === "string" ? opts["--dir"] : null,
        only: (only as SkillTarget | undefined) ?? null,
      });
    }
    if (cmd === "wrap") {
      // Removed in 0.23.0. Answered explicitly rather than falling through to
      // the generic unknown-command path, so a script that still says
      // `gjallar wrap` is told what to run instead of only that it is wrong.
      process.stderr.write(
        "gjallar wrap was removed in 0.23.0. Use gjallar init — it writes the " +
          "same entry file, and adds any missing project files without " +
          "overwriting what you already have.\n",
      );
      return 2;
    }
    if (cmd === "init") {
      // One scaffolder. `wrap` was a second name for it until 0.23.0 —
      // separate originally because it uploaded the operator's source to a
      // hosted analyzer, and that is gone.
      const { opts } = parseOptions(rest, {
        booleans: ["--force-new", "--force", "--dry-run"],
        values: [
          "--name", "--description", "--capabilities", "--industry",
          "--framework", "--provider", "--dir", "--out",
        ],
      });
      const str = (k: string): string | null =>
        typeof opts[k] === "string" ? (opts[k] as string) : null;
      return await cmdInit({
        name: str("--name"),
        description: str("--description"),
        capabilities: str("--capabilities"),
        industry: str("--industry"),
        framework: str("--framework"),
        provider: str("--provider"),
        dir: str("--dir"),
        out: str("--out"),
        forceNew: opts["--force-new"] === true,
        force: opts["--force"] === true,
        dryRun: opts["--dry-run"] === true,
      });
    }
    if (cmd === "verify") {
      const { positionals } = parseOptions(rest, {
        booleans: [],
        values: [],
        maxPositionals: 1,
      });
      const url = positionals[0];
      if (url === undefined) throw new UsageError("verify: the url argument is required");
      return await cmdVerify({ url });
    }
    if (cmd === "publish") {
      const { positionals, opts } = parseOptions(rest, {
        booleans: ["--republish"],
        values: ["--email", "--business"],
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
        republish: opts["--republish"] === true,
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
