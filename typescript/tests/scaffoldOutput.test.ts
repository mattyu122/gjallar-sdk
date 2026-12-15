/**
 * What `gjallar init` writes — the entry file, and the files around it.
 *
 * Mirror of the Python suite's `tests/test_scaffold.py`. The entry file is one
 * artifact regardless of what it lands next to: scaffolding into an empty
 * directory and into a repository that already has a `package.json` must
 * produce the same `gjallar_deploy.<ext>`, byte for byte. That used to be
 * parity between two commands, `init` and `wrap`; 0.23.0 removed the second
 * name and the property is now about the two situations one command meets.
 *
 * The rest pins the files init adds around the entry: every run line in them
 * must name the entry file that was actually written.
 *
 * Hermetic: every case runs inside fresh `os.tmpdir()` directories passed via
 * `cwd`; prompts are injected; stdin is never read.
 */

import { once } from "node:events";
import type { AddressInfo } from "node:net";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ADAPTER_BASENAME,
  ADAPTER_TEMPLATES,
  CHOOSE_ONLY_FRAMEWORKS,
  SUPPORTED_FRAMEWORKS,
  renderAdapter,
} from "../src/adapters.js";
import type { FrameworkId } from "../src/adapters.js";
import { cmdInit } from "../src/commands/init.js";
import type { GjallarAgent } from "../src/agent.js";
import { INSTRUCTION_BLOCK } from "../src/needs.js";
import { createGjallarApp } from "../src/server.js";

let dirs: string[] = [];

function scratch(prefix: string): string {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  dirs.push(dir);
  return dir;
}

beforeEach(() => {
  vi.spyOn(process.stdout, "write").mockImplementation((() => true) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
  dirs = [];
});

/** Every metadata flag, so nothing falls to a prompt or a placeholder. */
const METADATA = {
  name: "Bella Italia",
  description: "Italian restaurant.",
  capabilities: "reservations,menu",
  industry: "restaurant",
};

/**
 * The default path: only the flags an operator is likely to type. With no
 * `--capabilities` the scaffolder falls to an empty list, which must still
 * land on the renderer's placeholder Action rather than nothing.
 */
const MINIMAL_METADATA = {
  name: "Bella Italia",
  description: "Italian restaurant.",
  industry: "restaurant",
};

const ENTRY = `${ADAPTER_BASENAME}.js`;

const noPrompt = async (message: string): Promise<string> => {
  throw new Error(`unexpected prompt: ${message}`);
};

/**
 * A directory that already has a manifest — the "adding Gjallar to an agent I
 * already have" case. It declares `"type": "module"` because a manifest that
 * omits it means CommonJS, which makes the scaffolder pick `.mjs` instead;
 * that choice is covered in `init.test.ts` and would only add noise here.
 */
function existingProject(): string {
  const dir = scratch("gjallar-existing-");
  writeFileSync(join(dir, "package.json"), JSON.stringify({ type: "module" }));
  return dir;
}

const PARITY_FRAMEWORKS = ["custom", ...CHOOSE_ONLY_FRAMEWORKS].filter(
  (id, i, all) => all.indexOf(id) === i,
);

describe("what gjallar init writes", () => {
  it.each(PARITY_FRAMEWORKS)(
    "%s: the entry file is the same in an empty and an existing project",
    async (framework) => {
    const freshDir = scratch("gjallar-fresh-");
    const existingDir = existingProject();

    expect(
      await cmdInit({ ...METADATA, framework, cwd: freshDir, prompt: noPrompt }),
    ).toBe(0);
    expect(await cmdInit({ ...METADATA, framework, cwd: existingDir, prompt: noPrompt })).toBe(0);

    const fromFresh = readFileSync(join(freshDir, ENTRY), "utf8");
    const fromExisting = readFileSync(join(existingDir, ENTRY), "utf8");
    expect(fromFresh).toBe(fromExisting);
    // And it is the defineAgent shape, reading publicUrl from the environment.
    expect(fromFresh).toContain("export const agent = defineAgent({");
    expect(fromFresh).toContain('publicUrl: process.env["GJALLAR_PUBLIC_URL"] ?? null');
    expect(fromFresh).toContain("brain: handler");
  });

  it.each(PARITY_FRAMEWORKS)(
    "%s: and the same when only name/description/industry are given",
    async (framework) => {
      const freshDir = scratch("gjallar-fresh-");
      const existingDir = existingProject();

      expect(
        await cmdInit({ ...MINIMAL_METADATA, framework, cwd: freshDir, prompt: noPrompt }),
      ).toBe(0);
      expect(await cmdInit({ ...MINIMAL_METADATA, framework, cwd: existingDir, prompt: noPrompt })).toBe(0);

      const fromFresh = readFileSync(join(freshDir, ENTRY), "utf8");
      const fromExisting = readFileSync(join(existingDir, ENTRY), "utf8");
      expect(fromFresh).toBe(fromExisting);
      // Neither side invents a capability TODO the other does not: both
      // promote the renderer's placeholder Action.
      expect(fromFresh).toContain('id: "your_capability_id"');
      expect(fromFresh).not.toMatch(/id: "TODO:/);
    },
  );

  it("writes the entry file and the project files in both situations", async () => {
    const freshDir = scratch("gjallar-fresh-");
    const existingDir = existingProject();
    await cmdInit({ ...METADATA, framework: "custom", cwd: freshDir, prompt: noPrompt });
    await cmdInit({ ...METADATA, framework: "custom", cwd: existingDir, prompt: noPrompt });

    const projectFiles = ["Dockerfile", "package.json", ".env.example", ".gitignore"];
    for (const file of projectFiles) {
      expect(existsSync(join(freshDir, file)), `fresh missing ${file}`).toBe(true);
    }
    // The project files are added in an existing repository too. What keeps
    // that repository safe is the write-if-absent rule, not a separate verb.
    for (const file of projectFiles) {
      expect(existsSync(join(existingDir, file)), `existing missing ${file}`).toBe(true);
    }
    // The old `main.js` entry is gone from init's output.
    expect(existsSync(join(freshDir, "main.js"))).toBe(false);
  });

  it("names the entry file that was actually written in every run line", async () => {
    const freshDir = scratch("gjallar-fresh-");
    await cmdInit({ ...METADATA, framework: "custom", cwd: freshDir, prompt: noPrompt });

    expect(readFileSync(join(freshDir, "Dockerfile"), "utf8")).toContain(
      `CMD ["node", "${ENTRY}"]`,
    );
    const pkg = JSON.parse(readFileSync(join(freshDir, "package.json"), "utf8")) as {
      main: string;
      scripts: { start: string };
    };
    expect(pkg.main).toBe(ENTRY);
    expect(pkg.scripts.start).toBe(`node ${ENTRY}`);
  });

  it("ships a GJALLAR_PUBLIC_URL line in .env.example", async () => {
    const freshDir = scratch("gjallar-fresh-");
    await cmdInit({ ...METADATA, framework: "custom", cwd: freshDir, prompt: noPrompt });
    const env = readFileSync(join(freshDir, ".env.example"), "utf8");
    // The line sits directly under a comment that explains it.
    expect(env).toMatch(/(^|\n)#[^\n]+\nGJALLAR_PUBLIC_URL=\n/);
  });
});

/**
 * The templates whose handler hands the message to something that runs
 * tools: an agent, a graph, a chain, a model call the operator adds tools to.
 * Without `evalLlm` Gjallar's "can you do this?" question reaches that
 * handler, and the tools run on the question's own words — five of six
 * production agents did, which is why 0.30.0 made `evalLlmFrom`. Named here
 * rather than derived, so a new template has to be put on one side on purpose.
 * Mirrors `_TOOL_RUNNING_FRAMEWORKS` in the Python suite's `test_scaffold.py`.
 */
const TOOL_RUNNING_FRAMEWORKS: readonly FrameworkId[] = [
  "mastra",
  "langgraph",
  "langchain",
  "vercel-ai",
  "openai-agents",
  "claude-agent-sdk",
];

/**
 * The model call each `ask` makes, confirmed against the vendor's current
 * release: every one was run against a local mock of the provider, which saw
 * one request, no tools, and the timeout fire. Mirrors `_CONFIRMED_ASK_CALLS`
 * in the Python suite.
 */
const CONFIRMED_ASK_CALLS: Readonly<Partial<Record<FrameworkId, readonly string[]>>> = {
  // ai 7.0 with @ai-sdk/openai 4.0. `system`, not ai 7's `instructions`: ai 5
  // and 6 have no `instructions`, and plain JS drops an unknown option
  // silently — with it the prompt that keeps the task as data. The abort
  // signal is a deadline for the whole call, retries included.
  "vercel-ai": [
    "const { text } = await generateText({",
    "model: myAgent,",
    "system,",
    "prompt,",
    "maxRetries: 0,",
    "abortSignal: AbortSignal.timeout(10_000),",
  ],
  // @mastra/core 1.71. A fresh Agent on the operator's model: their own agent
  // with tools off still ran a tool the model asked for, and read and wrote
  // its memory. One step, so a stray tool call buys no second model call. An
  // abort resolves with finishReason "aborted" instead of rejecting.
  mastra: [
    'import { Agent } from "@mastra/core/agent";',
    "const evaluator = new Agent({",
    "instructions: system,",
    "model: await myAgent.getModel(),",
    "maxSteps: 1,",
    "abortSignal: AbortSignal.timeout(10_000),",
    'if (finishReason === "aborted")',
  ],
  // @openai/agents 0.18. A fresh Agent on the operator's model: `clone()` sent
  // their tools, a required toolChoice and their output schema. One turn — a
  // reasoning-only reply made the default loop call the model ten times — and
  // a Runner of its own, since top-level run() cannot turn tracing off.
  "openai-agents": [
    'import { Agent, Runner, run } from "@openai/agents";',
    "const evaluator = new Agent({",
    "instructions: system,",
    "model: myAgent.model,",
    "new Runner({ tracingDisabled: true }).run(evaluator, prompt, {",
    "maxTurns: 1,",
    "signal: AbortSignal.timeout(10_000),",
    'return String(result.finalOutput ?? "");',
  ],
  // langchain 1.5 / @langchain/core 1.2. A compiled graph or a Runnable
  // exposes no model of its own, so initChatModel builds one. The call
  // option `timeout` is a deadline for the whole call (a trickled body
  // stopped at 10 s), and retries off: the default six took 157 s.
  langgraph: [
    'import { initChatModel } from "langchain";',
    'const model = await initChatModel("openai:gpt-4o-mini", { maxRetries: 0 });',
    '[["system", system], ["user", prompt]],',
    "{ timeout: 10_000 },",
    "return reply.text;",
  ],
  // @anthropic-ai/claude-agent-sdk 0.3.284 (CLI 2.1.284). The SDK runs Claude
  // Code, so a plain call means turning each part of it off; every option was
  // seen doing harm on a mock when left out — see `_CONFIRMED_ASK_CALLS` in
  // the Python suite. `env` replaces the child's environment here (Python's
  // merges), hence the spread.
  "claude-agent-sdk": [
    "systemPrompt: system,",
    'model: "haiku",',
    'thinking: { type: "disabled" },',
    "tools: [],",
    "maxTurns: 1,",
    "settingSources: [],",
    "strictMcpConfig: true,",
    "verbatimPrompts: true,",
    "persistSession: false,",
    "abortController,",
    "...process.env,",
    'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",',
    'CLAUDE_CODE_MAX_RETRIES: "0",',
    'API_TIMEOUT_MS: "8000",',
    "const timer = setTimeout(() => abortController.abort(), 10_000);",
    "if (msg.error) throw new Error(`model call failed: ${msg.error}`);",
    '} else if (msg.type === "result" && msg.is_error) {',
  ],
};
// The same call: LangChain's own chat model is the one plain call either way.
const CONFIRMED = CONFIRMED_ASK_CALLS as Partial<Record<FrameworkId, readonly string[]>>;
CONFIRMED.langchain = CONFIRMED_ASK_CALLS.langgraph;

/** Packages an `ask` imports that its framework does not already bring. */
const ASK_PACKAGES: Readonly<Partial<Record<FrameworkId, readonly string[]>>> = {
  langgraph: ["langchain", "@langchain/openai"],
  langchain: ["langchain", "@langchain/openai"],
};

const RENDER = {
  name: "Bella Italia",
  description: "Books tables.",
  industry: "restaurant",
  capabilities: [],
  lang: "js" as const,
};

/** The generated `ask`, from its signature to its closing brace. */
function askSource(source: string): string {
  const start = source.search(/^(async )?function ask\(/m);
  expect(start, "no top-level function ask(").toBeGreaterThanOrEqual(0);
  return source.slice(start, source.indexOf("\n}\n", start) + 2);
}

describe("an unedited custom scaffold", () => {
  it("answers a task through its own server, as the quickstart says it echoes", async () => {
    const dir = scratch("gjallar-custom-");
    expect(await cmdInit({ ...METADATA, framework: "custom", cwd: dir, prompt: noPrompt })).toBe(0);
    // Run the file as generated, its SDK import pointed at this checkout.
    const source = readFileSync(join(dir, ENTRY), "utf8").replace(
      /from "gjallar-sdk"/g,
      `from ${JSON.stringify(new URL("../src/index.ts", import.meta.url).pathname)}`,
    );
    const entry = join(dir, "scaffold.mjs");
    writeFileSync(entry, source);
    vi.stubEnv("GJALLAR_PUBLIC_URL", "");

    const { agent } = (await import(/* @vite-ignore */ entry)) as { agent: GjallarAgent };
    const server = createGjallarApp(agent).listen(0, "127.0.0.1");
    await once(server, "listening");
    const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
    try {
      const post = (body: unknown) =>
        fetch(`${base}/a2a`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(body),
        }).then((r) => r.json() as Promise<Record<string, any>>);

      const sent = await post({
        jsonrpc: "2.0",
        id: 1,
        method: "SendMessage",
        params: { message: { messageId: "m", role: "ROLE_USER", parts: [{ text: "hello" }] } },
      });
      expect(sent["error"], JSON.stringify(sent)).toBeUndefined();
      expect(sent["result"]["task"]["status"]["state"]).toBe("TASK_STATE_COMPLETED");
      const reply = sent["result"]["task"]["artifacts"][0]["parts"][0]["text"] as string;
      expect(reply.endsWith("hello")).toBe(true);
      expect(reply).not.toContain(INSTRUCTION_BLOCK);

      const direct = await post({ message: "hello" });
      expect(direct["error"], JSON.stringify(direct)).toBeUndefined();
      expect((direct["response"] as string).endsWith("hello")).toBe(true);
    } finally {
      vi.unstubAllEnvs();
      server.closeAllConnections();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});

describe("how a scaffold answers Gjallar's self-evaluation", () => {
  it("classifies every template: tool-running, standalone or the blank slate", () => {
    const standalone = SUPPORTED_FRAMEWORKS.filter((f) => ADAPTER_TEMPLATES[f].agentImport === null);
    expect([...TOOL_RUNNING_FRAMEWORKS, ...standalone, "custom"].sort()).toEqual(
      [...SUPPORTED_FRAMEWORKS].sort(),
    );
  });

  it.each(SUPPORTED_FRAMEWORKS)(
    "%s: evalLlm answers it with ask() exactly where the handler runs tools",
    (framework) => {
      const source = renderAdapter(framework, RENDER);
      if (!TOOL_RUNNING_FRAMEWORKS.includes(framework)) {
        // A standalone brain is one model call that follows the question's
        // instructions, and `custom` echoes: the default path is right.
        expect(source).not.toContain("evalLlm");
        return;
      }
      // `actions`, not a copy of its ids: the verdict may name only
      // capabilities on the card, and the card is built from that list.
      expect(source).toContain("\n  evalLlm: evalLlmFrom(ask, actions),\n");
      expect(source).toMatch(/^import \{[^}]*\bevalLlmFrom\b[^}]*\} from "gjallar-sdk";$/m);
    },
  );

  it.each(TOOL_RUNNING_FRAMEWORKS)("%s: one comment line above evalLlm says why", (framework) => {
    const lines = renderAdapter(framework, RENDER).split("\n");
    const at = lines.findIndex((line) => line.trimStart().startsWith("evalLlm:"));
    expect(at, "no evalLlm: line").toBeGreaterThan(1);
    expect(lines[at - 1]).toMatch(/^\s*\/\/ .*\btools\b/);
    // The reason fits on one line.
    expect(lines[at - 2]).not.toMatch(/^\s*\/\//);
  });

  it.each(TOOL_RUNNING_FRAMEWORKS)("%s: ask takes the system prompt and the question", (framework) => {
    expect(askSource(renderAdapter(framework, RENDER))).toMatch(
      /^(async )?function ask\(system, prompt\) \{/,
    );
    expect(askSource(renderAdapter(framework, { ...RENDER, lang: "ts" }))).toMatch(
      /^(async )?function ask\(system: string, prompt: string\): (Promise<string>|string) \{/,
    );
  });

  it.each(TOOL_RUNNING_FRAMEWORKS)("%s: ask puts a ten-second deadline on the whole call", (framework) => {
    // Gjallar allows about 20 s for the round, and a client's own timeout
    // bounds each read, not the call. An abort signal, an aborted controller
    // or LangChain's call `timeout` ends the whole call. Mirrors the async
    // half of test_ask_is_bounded_without_waiting_behind_task_handlers in the
    // Python suite: every npm client is async, and Node has one event loop, so
    // there is no request thread to keep a plain ask on as Python does for its
    // synchronous clients.
    expect(askSource(renderAdapter(framework, RENDER))).toMatch(
      /AbortSignal\.timeout\(10_000\)|abortController\.abort\(\), 10_000\)|\{ timeout: 10_000 \}/,
    );
  });

  it.each(TOOL_RUNNING_FRAMEWORKS)(
    "%s: ask never drives the wrapped agent and passes no tools",
    (framework) => {
      const ask = askSource(renderAdapter(framework, RENDER));
      // Never the handler, never a method that runs the operator's agent,
      // never the agent handed to a runner or passed as the call's options.
      expect(ask).not.toMatch(/\bhandler\(/);
      expect(ask).not.toMatch(/\bmyAgent\.(generate|stream|invoke|batch|run|execute)\w*\(/);
      expect(ask).not.toMatch(/\brun\(\s*myAgent\b|\boptions: myAgent\b/);
      // An empty list is how some clients spell "no tools"; nothing else is.
      expect(ask).not.toMatch(/\btools: \[\s*[^\]\s]/);
    },
  );

  it("has a confirmed call for every tool-running template", () => {
    expect(Object.keys(CONFIRMED_ASK_CALLS).sort()).toEqual([...TOOL_RUNNING_FRAMEWORKS].sort());
  });

  it.each(Object.keys(CONFIRMED_ASK_CALLS) as FrameworkId[])(
    "%s: ask makes the confirmed model call",
    (framework) => {
      const source = renderAdapter(framework, RENDER);
      for (const fragment of CONFIRMED_ASK_CALLS[framework] ?? []) {
        expect(source).toContain(fragment);
      }
    },
  );

  it.each(Object.keys(ASK_PACKAGES) as FrameworkId[])(
    "%s: the packages ask imports reach the install hint",
    async (framework) => {
      const packages = ASK_PACKAGES[framework] ?? [];
      expect(ADAPTER_TEMPLATES[framework].packages).toEqual(expect.arrayContaining(packages));
      const dir = scratch("gjallar-eval-");
      expect(await cmdInit({ ...MINIMAL_METADATA, framework, cwd: dir, prompt: noPrompt })).toBe(0);

      const printed = vi
        .mocked(process.stdout.write)
        .mock.calls.map(([chunk]) => String(chunk))
        .join("");
      const install = printed.split("\n").find((line) => line.includes("npm install "));
      expect(install, printed).toBeDefined();
      for (const pkg of packages) expect(install?.split(/\s+/)).toContain(pkg);
    },
  );

  it.each(TOOL_RUNNING_FRAMEWORKS)("%s: init writes the evaluator into the entry file", async (framework) => {
    const dir = scratch("gjallar-eval-");
    expect(await cmdInit({ ...MINIMAL_METADATA, framework, cwd: dir, prompt: noPrompt })).toBe(0);
    expect(readFileSync(join(dir, ENTRY), "utf8")).toContain(
      "\n  evalLlm: evalLlmFrom(ask, actions),\n",
    );
  });
});
