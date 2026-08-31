/**
 * Scaffold templates emitted by `gjallar init`.
 *
 * Port of the Python SDK's `_init_templates.py`, translated to the Node
 * ecosystem: `main.js` instead of `main.py`, `package.json` instead of
 * `requirements.txt`, `node:20-slim` instead of `python:3.12-slim`.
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
 *   - A new LLM provider is added (a new entry in `PROVIDER_BLOCKS`)
 *   - The default deployment artifact changes (currently the Dockerfile)
 *
 * Design note on TODO placeholders (inherited from Python 0.7.0a4):
 *   `gjallar init` runs against an EMPTY directory — there is no code yet to
 *   ground real metadata in. So instead of prompting for description /
 *   capabilities / industry up front (and getting rushed guesses), the
 *   scaffold ships `TODO:` values in those slots. The operator fills them in
 *   by hand once the handler is real, or runs `gjallar wrap` against working
 *   code.
 */

import { VERSION } from "./index.js";

// ---------------------------------------------------------------------------
// Default TODO placeholders
// ---------------------------------------------------------------------------

export const TODO_DESCRIPTION = "TODO: describe what your agent solves in 1-2 sentences";
export const TODO_CAPABILITIES: readonly string[] = ["TODO: e.g. answers questions"];
export const TODO_INDUSTRY = "TODO: e.g. software / SaaS";

// ---------------------------------------------------------------------------
// Providers
// ---------------------------------------------------------------------------

export const SCAFFOLD_PROVIDERS = ["claude", "openai", "custom"] as const;
export type ScaffoldProvider = (typeof SCAFFOLD_PROVIDERS)[number];

export function isScaffoldProvider(value: string): value is ScaffoldProvider {
  return (SCAFFOLD_PROVIDERS as readonly string[]).includes(value);
}

/** The env var each provider template reads. `custom` needs none. */
export const PROVIDER_ENV_KEY: Record<ScaffoldProvider, string> = {
  claude: "ANTHROPIC_API_KEY",
  openai: "OPENAI_API_KEY",
  custom: "",
};

// ---------------------------------------------------------------------------
// Small formatting helpers
// ---------------------------------------------------------------------------

/** A user string as a JS/JSON string literal (quotes + escapes included). */
function jsString(value: string): string {
  return JSON.stringify(value);
}

/** A JS array literal of strings: `["a", "b"]`. */
function jsStringArray(items: readonly string[]): string {
  return `[${items.map(jsString).join(", ")}]`;
}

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

// ---------------------------------------------------------------------------
// main.js — handler block per provider
// ---------------------------------------------------------------------------
//
// The Python templates call the SDK's bundled `claude()` / `openai()`
// adapters. This SDK ships no provider adapters (zero runtime dependencies,
// and `llm.py` is explicitly out of the port's scope — see DESIGN.md), so the
// generated handler calls the provider's HTTP API with global `fetch`. Same
// request/response shapes as `llm.py`, same default models, no `npm install`
// beyond the SDK itself.

function claudeBlock(name: string): string {
  return `// Your Anthropic API key. \`export ANTHROPIC_API_KEY=...\` before running.
const ANTHROPIC_API_KEY = process.env.ANTHROPIC_API_KEY;
if (!ANTHROPIC_API_KEY) {
  throw new Error("ANTHROPIC_API_KEY is not set — export it before starting the agent.");
}

// The LLM's system prompt — shapes every response. 2-3 sentences,
// specific to your agent's role and key constraints. Nothing else in this
// file decides how the agent answers, so leaving the TODO in place
// publishes a stub personality.
const SYSTEM = ${jsString(
    `TODO: You are ${name}. Add 2-3 sentences on this agent's role and key constraints.`,
  )};

/** Answer one message. Return a string; throw to surface a failure. */
async function handler(message) {
  const response = await fetch("https://api.anthropic.com/v1/messages", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-api-key": ANTHROPIC_API_KEY,
      "anthropic-version": "2023-06-01",
    },
    body: JSON.stringify({
      model: "claude-sonnet-4-5",
      max_tokens: 1024,
      system: SYSTEM,
      messages: [{ role: "user", content: message }],
    }),
    signal: AbortSignal.timeout(25000),
  });
  if (!response.ok) {
    throw new Error(\`anthropic \${response.status}: \${await response.text()}\`);
  }
  const data = await response.json();
  const text = (data.content ?? [])
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("");
  return text || "(no response)";
}`;
}

function openaiBlock(name: string): string {
  return `// Your OpenAI API key. \`export OPENAI_API_KEY=...\` before running.
// BASE_URL points at any OpenAI-compatible provider (Groq, Together,
// Ollama in OpenAI mode, ...) — the wire shape is identical.
const OPENAI_API_KEY = process.env.OPENAI_API_KEY;
if (!OPENAI_API_KEY) {
  throw new Error("OPENAI_API_KEY is not set — export it before starting the agent.");
}
const BASE_URL = process.env.OPENAI_BASE_URL ?? "https://api.openai.com/v1";

// The LLM's system prompt — shapes every response. 2-3 sentences,
// specific to your agent's role and key constraints. Nothing else in this
// file decides how the agent answers, so leaving the TODO in place
// publishes a stub personality.
const SYSTEM = ${jsString(
    `TODO: You are ${name}. Add 2-3 sentences on this agent's role and key constraints.`,
  )};

/** Answer one message. Return a string; throw to surface a failure. */
async function handler(message) {
  const response = await fetch(\`\${BASE_URL.replace(/\\/+$/, "")}/chat/completions\`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      authorization: \`Bearer \${OPENAI_API_KEY}\`,
    },
    body: JSON.stringify({
      model: "gpt-4o-mini",
      max_tokens: 1024,
      messages: [
        { role: "system", content: SYSTEM },
        { role: "user", content: message },
      ],
    }),
    signal: AbortSignal.timeout(25000),
  });
  if (!response.ok) {
    throw new Error(\`openai \${response.status}: \${await response.text()}\`);
  }
  const data = await response.json();
  return data.choices?.[0]?.message?.content || "(no response)";
}`;
}

function customBlock(): string {
  return `/** Answer one message. Return a string; throw to surface a failure. */
async function handler(message) {
  // TODO: replace with your agent logic. Call your LLM / tools /
  //       database / external API / etc. Must return a string.
  return \`You said: \${message}\`;
}`;
}

const PROVIDER_BLOCKS: Record<ScaffoldProvider, (name: string) => string> = {
  claude: claudeBlock,
  openai: openaiBlock,
  custom: () => customBlock(),
};

export interface MainJsOptions {
  name: string;
  description: string;
  capabilities: readonly string[];
  industry: string;
  provider: ScaffoldProvider;
}

/**
 * Compose the scaffold's `main.js`.
 *
 * Mirrors Python's generated `main.py`: a module docstring flagging the
 * TODOs, a handler, and one `serve()` call carrying the card metadata.
 *
 * Until 0.20.0 this also emitted a commented-out `Action` + `Probe` block and
 * imported both symbols. `Probe` was removed in 0.20.0, so that import named
 * an export the package no longer has — an ESM link-time crash on the first
 * `node main.js`. Capabilities are plain strings here, exactly as in Python.
 */
export function mainJs(opts: MainJsOptions): string {
  return `/**
 * ${opts.name} — Gjallar network agent.
 *
 * Generated by \`gjallar init\`. Any field whose value starts with
 * \`TODO:\` still needs your attention before submitting to the registry.
 * Two ways to fill them in:
 *
 *   1. Edit this file by hand once you know what your agent does.
 *   2. Write your handler logic first, then run \`gjallar wrap\` — it reads
 *      the real code and suggests metadata values.
 *
 * Run it:    npm install && node main.js
 * Check it:  gjallar verify http://localhost:8080
 */
import { serve } from "gjallar-sdk";

${PROVIDER_BLOCKS[opts.provider](opts.name)}

await serve({
  name: ${jsString(opts.name)},
  // What your agent does, 1-2 sentences (under 400 chars).
  description: ${jsString(opts.description)},
  // 3-8 concrete verb-noun phrases that users would search for.
  // Examples: "takes reservations", "summarizes pdfs", "schedules meetings".
  // These are how the network finds you, so write what a user would type.
  capabilities: ${jsStringArray(opts.capabilities)},
  // Industry from the curated vocab. Common: restaurant, retail / e-commerce,
  // software / SaaS, professional services, healthcare, education / tutoring,
  // real estate, financial services, beauty / personal care, ...
  industry: ${jsString(opts.industry)},
  handler,
  // No \`port\` on purpose: serve() reads $PORT and falls back to 8080, so
  // hosts that inject a port at runtime (Render / Railway / Fly / Cloud Run /
  // Heroku) work out-of-the-box. Pass \`port: 3000\` to pin it.
});
`;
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
}

/**
 * A fresh `package.json` for the scaffold.
 *
 * `"type": "module"` is load-bearing: this SDK is ESM-only, and without it
 * `node main.js` dies with "Cannot use import statement outside a module" —
 * the single most common first-run failure.
 */
export function packageJson(opts: PackageJsonOptions): string {
  const pkg: Record<string, unknown> = {
    name: opts.slug,
    version: "0.1.0",
    private: true,
    // A TODO placeholder is useful inside main.js (the operator edits it
    // there); echoing it into package.json's description is just noise.
    ...(opts.description.startsWith("TODO:") ? {} : { description: opts.description }),
    // ESM-only SDK — see the doc comment above.
    type: "module",
    main: "main.js",
    scripts: { start: "node main.js" },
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
 */
export function mergePackageJson(existing: string): PackageJsonMerge {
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
  if (type === undefined) {
    nextPkg["type"] = "module";
    changed = true;
  } else if (type !== "module") {
    warnings.push(
      `package.json sets "type": ${JSON.stringify(type)} — ${SDK_PACKAGE_NAME} is ` +
        `ESM-only, so \`node main.js\` will fail until you set "type": "module".`,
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
  const prefix = existing.endsWith("\n") || existing === "" ? existing : `${existing}\n`;
  return `${prefix}${missing.join("\n")}\n`;
}

// ---------------------------------------------------------------------------
// Container + env manifests
// ---------------------------------------------------------------------------

export const DOCKERFILE = `FROM node:20-slim
WORKDIR /app
COPY package*.json ./
# The scaffold ships no lockfile, so \`npm install\` (not \`npm ci\`). Commit
# package-lock.json and switch to \`npm ci --omit=dev\` for reproducible builds.
RUN npm install --omit=dev
COPY . .
EXPOSE 8080
CMD ["node", "main.js"]
`;

export const ENV_EXAMPLE = `# Copy to .env and fill in the key for your chosen provider.
# (The scaffold uses the one you selected in \`gjallar init\`.)
#
# Node does NOT read .env automatically. Either export the vars, or run
# \`node --env-file=.env main.js\` (Node >= 20.6).
ANTHROPIC_API_KEY=
OPENAI_API_KEY=
`;

// ---------------------------------------------------------------------------
// README composer — formatted at scaffold time with the user's metadata.
// ---------------------------------------------------------------------------

/**
 * Compose a per-agent README with the unified-contract endpoint table.
 *
 * The endpoint table here is what new operators see first — it must always
 * match the canonical contract in `docs/protocols/agent-card-schema.md`.
 *
 * `description` may be the TODO placeholder (the common case when the
 * operator passed no `--description`). It is rendered as an explicit
 * invitation to edit so the placeholder can't hide.
 */
export function readme(name: string, description: string, provider: ScaffoldProvider): string {
  const envKey = PROVIDER_ENV_KEY[provider];
  const envLine = envKey ? `export ${envKey}=...\n` : "";
  const image = slugify(name);

  const descriptionSection = description.startsWith("TODO:")
    ? `_TODO: describe what ${name} solves. ` +
      "You can edit this line and `main.js`'s `description:` together._"
    : description;

  return `# ${name}

${descriptionSection}

Gjallar agent built with the \`gjallar-sdk\` package.

## Run locally

\`\`\`
npm install
${envLine}node main.js
\`\`\`

The agent serves these endpoints on :8080:

| Endpoint                          | Purpose                                    |
|-----------------------------------|--------------------------------------------|
| \`/.well-known/gjallar.json\`      | Agent card (canonical liveness signal)     |
| \`/a2a\` (method \`message/send\`)    | Handle a task - your invoke handler        |

Gjallar also sends self-evaluation prompts through \`message/send\`
(flagged via \`metadata.gjallar.intent="self_evaluate"\`). Your
normal handler processes them - no second endpoint to implement.
See [gjallarai.com/docs](https://gjallarai.com/docs) for the full
protocol details.

## Verify

\`\`\`
gjallar verify http://localhost:8080
\`\`\`

This checks the things the network can actually check from outside: that
your card is reachable and points at its own origin, that a real
\`message/send\` round trip works, and that an unknown method answers
correctly. What your agent claims it can do is not something \`verify\`
can settle — the network learns that from how you answer real calls.

## Deploy

The scaffold ships a \`Dockerfile\`. Build the image and deploy
the container to any HTTPS host - Render, Railway, Fly.io,
Cloud Run, App Runner, Heroku, a VPS you already own, anywhere
a container runs:

\`\`\`
docker build -t ${image} .
docker run -p 8080:8080 -e ${envKey || "YOUR_KEY"}=... ${image}
\`\`\`

Make sure your host serves the container over HTTPS on a public
URL - that URL is what you paste into the Gjallar registry.
`;
}
