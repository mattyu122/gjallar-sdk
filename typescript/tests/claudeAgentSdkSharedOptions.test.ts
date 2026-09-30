/**
 * Tasks run side by side, and the Claude Agent SDK scaffold's options serve them all.
 *
 * The SDK runs up to 64 tasks at once by default (GJALLAR_HANDLER_CONCURRENCY),
 * and the entry file handed every one of them the one options object the
 * operator imports. Measured on @anthropic-ai/claude-agent-sdk 0.3.285 against
 * a local mock of the Messages API:
 *
 * - an in-process MCP server from `createSdkMcpServer()` connects to one
 *   query at a time: of five overlapping tasks, one used its tool and four
 *   were offered none of its tools and answered anyway, with only a
 *   debug-level log;
 * - aborting a shared `abortController` failed every task in flight, and
 *   every later task the moment it started;
 * - `continue: true` put customer 1's message in customer 2's model request,
 *   and `resume` without `forkSession` put every customer in one conversation;
 * - a fixed `sessionId` failed every task after the first ("already in use").
 *
 * These tests run the rendered file (the JavaScript variant, and the
 * TypeScript one with its types stripped) in a scratch directory whose
 * `@anthropic-ai/claude-agent-sdk` is a stand-in keeping the one limit the
 * first finding depends on: an in-process server takes one connection at a
 * time, and `query()` runs without a server it cannot connect, saying nothing.
 *
 * The session options are refused by the Python scaffold too (mirror:
 * `tests/test_claude_agent_sdk_shared_options.py`); the in-process server and
 * the abort controller are npm's alone — see typescript/DESIGN.md.
 */

import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import ts from "typescript";
import { afterEach, describe, expect, it } from "vitest";

import { renderAdapter } from "../src/adapters.js";
import type { ProjectLang } from "../src/project-detection.js";

/** What the stand-ins share with a test, through `globalThis`. */
interface Scaffold {
  /** Each `query()` waits here before answering, so its tasks overlap. */
  overlap: () => Promise<void>;
  /** The options each `query()` was given, in call order. */
  sent: Record<string, unknown>[];
  brain?: (message: string) => Promise<string>;
}

const STATE_KEY = "__claudeSharedOptionsTest";
const TASKS = 5;
const SESSION = "5f0c6f3e-2b0e-4a57-9d3c-7c1e9f7b2a10";

// @anthropic-ai/claude-agent-sdk as far as these tests reach. An in-process
// server refuses a second connection while it has one (@modelcontextprotocol's
// Protocol.connect: "Already connected to a transport"), and the SDK's
// Query.connectSdkMcpServer then drops it from that query with a debug-level
// log. A query holds its servers until it has answered.
const STANDIN_CLAUDE_AGENT_SDK = `
class InProcessServer {
  connected = false;
  async connect() {
    if (this.connected) throw new Error("Already connected to a transport.");
    this.connected = true;
  }
  async close() {
    this.connected = false;
  }
}

export function createSdkMcpServer({ name }) {
  return { type: "sdk", name, instance: new InProcessServer() };
}

export async function* query({ prompt, options }) {
  const scaffold = globalThis.${STATE_KEY};
  scaffold.sent.push(options);
  const tools = [];
  const held = [];
  for (const [name, server] of Object.entries(options?.mcpServers ?? {})) {
    if (server.type === "sdk") {
      try {
        await server.instance.connect();
      } catch {
        continue;
      }
      held.push(server.instance);
    }
    tools.push(name);
  }
  try {
    await scaffold.overlap();
    yield { type: "assistant", message: { content: [{ type: "text", text: "tools: " + tools.join(",") }] } };
  } finally {
    for (const instance of held) await instance.close();
  }
}
`;

// Every name the scaffold imports from gjallar-sdk; only the brain matters here.
const STANDIN_GJALLAR_SDK = `
export class Action {
  constructor(fields) { Object.assign(this, fields); }
}
export function defineAgent(config) {
  globalThis.${STATE_KEY}.brain = config.brain;
  return { run: async () => {} };
}
export function evalLlmFrom(ask, capabilities) {
  return async () => ({ ask, capabilities });
}
export const resolvePort = () => 8080;
export const setGjallarLogLevel = () => {};
`;

/** The operator's module, given the name the scaffold imports from it. */
type OperatorModule = (exportName: string) => string;

const IMPORT_SERVERS = 'import { createSdkMcpServer } from "@anthropic-ai/claude-agent-sdk";\n';

const serverPerTask: OperatorModule = (name) =>
  `${IMPORT_SERVERS}export const ${name} = () => ({ mcpServers: { tools: createSdkMcpServer({ name: "tools" }) } });\n`;

const serverPerTaskAsync: OperatorModule = (name) =>
  `${IMPORT_SERVERS}export const ${name} = async () => ({ mcpServers: { tools: createSdkMcpServer({ name: "tools" }) } });\n`;

const oneServerInOptions: OperatorModule = (name) =>
  `${IMPORT_SERVERS}export const ${name} = { mcpServers: { tools: createSdkMcpServer({ name: "tools" }) } };\n`;

const oneServerFromFunction: OperatorModule = (name) =>
  `${IMPORT_SERVERS}const tools = createSdkMcpServer({ name: "tools" });\n` +
  `export const ${name} = () => ({ mcpServers: { tools } });\n`;

// A stdio server is configuration: each query starts a process of its own.
const configOnly: OperatorModule = (name) =>
  `export const ${name} = { systemPrompt: "You are Bella.", mcpServers: { files: { type: "stdio", command: "files-mcp" } } };\n`;

const optionsObject =
  (options: string): OperatorModule =>
  (name) =>
    `export const ${name} = ${options};\n`;

const optionsFunction =
  (options: string): OperatorModule =>
  (name) =>
    `import { randomUUID } from "node:crypto";\nexport const ${name} = () => (${options});\n`;

let dirs: string[] = [];

afterEach(() => {
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
  dirs = [];
  Reflect.deleteProperty(globalThis, STATE_KEY);
});

function writePackage(dir: string, name: string, source: string): void {
  const root = join(dir, "node_modules", ...name.split("/"));
  mkdirSync(root, { recursive: true });
  writeFileSync(join(root, "package.json"), JSON.stringify({ name, type: "module", exports: "./index.js" }));
  writeFileSync(join(root, "index.js"), source);
}

/** A gate that opens once `parties` callers are waiting at it. */
function barrier(parties: number): () => Promise<void> {
  let waiting = 0;
  let open: () => void = () => {};
  const opened = new Promise<void>((resolve) => {
    open = resolve;
  });
  return () => {
    waiting += 1;
    if (waiting >= parties) open();
    return opened;
  };
}

/**
 * Render the scaffold, point its import at `operatorModule`, load it — which
 * is when the scaffold checks the options it was given. `overlapping` tasks
 * are held until all of them are in flight.
 */
async function loadScaffold(
  lang: ProjectLang,
  operatorModule: OperatorModule,
  overlapping = 1,
): Promise<Scaffold> {
  const dir = mkdtempSync(join(tmpdir(), "gjallar-claude-shared-"));
  dirs.push(dir);
  writeFileSync(join(dir, "package.json"), JSON.stringify({ type: "module" }));
  writePackage(dir, "@anthropic-ai/claude-agent-sdk", STANDIN_CLAUDE_AGENT_SDK);
  writePackage(dir, "gjallar-sdk", STANDIN_GJALLAR_SDK);

  const rendered = renderAdapter("claude-agent-sdk", {
    name: "Bella Italia",
    description: "Books tables.",
    industry: "restaurant",
    capabilities: ["reservations"],
    lang,
  });
  // The operator's TODO (1 of 2): the import names their options.
  const anchor = /^import \{ (\w+) as myAgent \} from "\.\/YOUR_MODULE\.js";$/m.exec(rendered);
  if (anchor?.[1] === undefined) throw new Error("the scaffold lost its import anchor");
  writeFileSync(join(dir, "YOUR_MODULE.js"), operatorModule(anchor[1]));
  const source =
    lang === "ts"
      ? ts.transpileModule(rendered, {
          compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
        }).outputText
      : rendered;
  const entry = join(dir, "gjallar_deploy.mjs");
  writeFileSync(entry, source);

  const scaffold: Scaffold = { overlap: barrier(overlapping), sent: [] };
  Reflect.set(globalThis, STATE_KEY, scaffold);
  await import(pathToFileURL(entry).href);
  return scaffold;
}

/** Run `count` customer tasks at once; their replies, in order. */
async function runTasks(scaffold: Scaffold, count: number): Promise<string[]> {
  const brain = scaffold.brain;
  if (brain === undefined) throw new Error("defineAgent() was never given a brain");
  return Promise.all(Array.from({ length: count }, (_, i) => brain(`Book table ${i + 1}.`)));
}

describe.each<ProjectLang>(["js", "ts"])("the Claude Agent SDK scaffold, tasks side by side (%s)", (lang) => {
  it.each([
    ["a function", serverPerTask],
    ["an async function", serverPerTaskAsync],
  ])("gives five overlapping tasks each the tools of a server %s builds", async (_, operatorModule) => {
    const scaffold = await loadScaffold(lang, operatorModule, TASKS);
    expect(await runTasks(scaffold, TASKS)).toEqual(Array(TASKS).fill("tools: tools"));
  });

  it("refuses to start, saying so, when your function returns no options", async () => {
    // A block body without `return`: TypeScript refuses it, JavaScript runs it.
    const operator: OperatorModule = (name) => `export const ${name} = () => { ({ maxTurns: 3 }); };\n`;
    await expect(loadScaffold(lang, operator)).rejects.toThrow(/myAgent/);
  });

  it("refuses to start with one in-process server for every task, naming it", async () => {
    await expect(loadScaffold(lang, oneServerInOptions)).rejects.toThrow(/mcpServers\.tools/);
  });

  it("refuses a function that hands every task the same in-process server", async () => {
    await expect(loadScaffold(lang, oneServerFromFunction)).rejects.toThrow(/mcpServers\.tools/);
  });

  it("serves overlapping tasks from one options object holding only configuration", async () => {
    const scaffold = await loadScaffold(lang, configOnly, TASKS);
    expect(await runTasks(scaffold, TASKS)).toEqual(Array(TASKS).fill("tools: files"));
  });

  it("refuses to start with one abortController for every task", async () => {
    // Aborting it would fail every task in flight, and every one after.
    const operator = optionsObject("{ abortController: new AbortController() }");
    await expect(loadScaffold(lang, operator)).rejects.toThrow(/abortController/);
  });

  it("gives each task the abortController your function makes for it", async () => {
    const scaffold = await loadScaffold(lang, optionsFunction("{ abortController: new AbortController() }"), 2);
    await runTasks(scaffold, 2);
    const [first, second] = scaffold.sent.map((options) => options["abortController"]);
    expect(first).toBeInstanceOf(AbortController);
    expect(second).toBeInstanceOf(AbortController);
    expect(first).not.toBe(second);
  });

  it("refuses to start continuing the last conversation", async () => {
    // It is the previous customer's.
    await expect(loadScaffold(lang, optionsObject("{ continue: true }"))).rejects.toThrow(/continue/);
  });

  it("refuses to start resuming one session for every customer", async () => {
    const operator = optionsObject(`{ resume: "${SESSION}" }`);
    await expect(loadScaffold(lang, operator)).rejects.toThrow(/resume/);
  });

  it("starts each task from its own copy of the session you resume", async () => {
    const scaffold = await loadScaffold(lang, optionsObject(`{ resume: "${SESSION}", forkSession: true }`));
    await runTasks(scaffold, 1);
    expect(scaffold.sent[0]).toMatchObject({ resume: SESSION, forkSession: true });
  });

  it("refuses to start with one sessionId for every task", async () => {
    // Every task after the first would fail: "already in use".
    const operator = optionsObject(`{ sessionId: "${SESSION}" }`);
    await expect(loadScaffold(lang, operator)).rejects.toThrow(/sessionId/);
  });

  it("gives each task the sessionId your function makes for it", async () => {
    const scaffold = await loadScaffold(lang, optionsFunction("{ sessionId: randomUUID() }"), 2);
    await runTasks(scaffold, 2);
    const [first, second] = scaffold.sent.map((options) => options["sessionId"]);
    expect(first).toMatch(/^[0-9a-f-]{36}$/);
    expect(second).toMatch(/^[0-9a-f-]{36}$/);
    expect(first).not.toBe(second);
  });
});
