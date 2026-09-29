/**
 * The Claude Agent SDK scaffold hands a customer's message to Claude Code as text.
 *
 * Mirror of the Python suite's `tests/test_claude_agent_sdk_scaffold.py`.
 * Claude Code reads a prompt the way it reads a person typing into it: an
 * `@/some/path` becomes that file's contents before the model sees it, a
 * message starting with `/name` runs that slash command, and the session loads
 * whatever settings the machine it runs on carries. Run against the real CLI
 * (2.1.284, a mock Messages API and planted files), the scaffold before these
 * tests sent a planted secret file to the model although it passed the
 * operator's own options: options that do not mention `verbatimPrompts` leave
 * the expansion on.
 *
 * These tests run the rendered file — the JavaScript variant, and the
 * TypeScript one with its types stripped — in a scratch directory whose
 * `@anthropic-ai/claude-agent-sdk` is a stand-in recording the options
 * `query()` receives, and whose `gjallar-sdk` stand-in hands back the brain
 * `defineAgent()` was given. The two defaults they check are 0.3.284's own:
 * `verbatimPrompts` omitted is false, `settingSources` omitted loads every
 * source (user, project and local).
 */

import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import ts from "typescript";
import { afterEach, describe, expect, it } from "vitest";

import { renderAdapter } from "../src/adapters.js";
import type { ProjectLang } from "../src/project-detection.js";

type Options = Record<string, unknown>;

/** What the stand-ins record, shared with them through `globalThis`. */
interface Recorded {
  operatorOptions: Options;
  calls: { prompt: string; options: Options | undefined }[];
  brain?: (message: string) => Promise<string>;
}

const STATE_KEY = "__claudeScaffoldTest";

const FAKE_CLAUDE_AGENT_SDK = `
export async function* query({ prompt, options }) {
  globalThis.${STATE_KEY}.calls.push({ prompt, options });
  yield { type: "assistant", message: { content: [{ type: "text", text: "Booked." }] } };
}
`;

// Every name the scaffold imports from gjallar-sdk; only the brain matters here.
const FAKE_GJALLAR_SDK = `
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

/** Render the scaffold, point its import at `operatorOptions`, load it. */
async function loadScaffold(lang: ProjectLang, operatorOptions: Options): Promise<Recorded> {
  const dir = mkdtempSync(join(tmpdir(), "gjallar-claude-scaffold-"));
  dirs.push(dir);
  writeFileSync(join(dir, "package.json"), JSON.stringify({ type: "module" }));
  writePackage(dir, "@anthropic-ai/claude-agent-sdk", FAKE_CLAUDE_AGENT_SDK);
  writePackage(dir, "gjallar-sdk", FAKE_GJALLAR_SDK);

  const rendered = renderAdapter("claude-agent-sdk", {
    name: "Bella Italia",
    description: "Books tables.",
    industry: "restaurant",
    capabilities: ["reservations"],
    lang,
  });
  // The operator's TODO (1 of 2): the import names their options.
  const anchor = /^import \{ (\w+) as myAgent \} from "\.\/YOUR_MODULE\.js";$/m.exec(rendered);
  if (anchor === null) throw new Error("the scaffold lost its import anchor");
  writeFileSync(
    join(dir, "YOUR_MODULE.js"),
    `export const ${anchor[1]} = globalThis.${STATE_KEY}.operatorOptions;\n`,
  );
  const source =
    lang === "ts"
      ? ts.transpileModule(rendered, {
          compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
        }).outputText
      : rendered;
  const entry = join(dir, "gjallar_deploy.mjs");
  writeFileSync(entry, source);

  const state: Recorded = { operatorOptions, calls: [] };
  Reflect.set(globalThis, STATE_KEY, state);
  await import(pathToFileURL(entry).href);
  return state;
}

/** Run one customer task through the loaded handler; the options `query()` got. */
async function optionsForOneTask(lang: ProjectLang, operatorOptions: Options): Promise<Options> {
  const state = await loadScaffold(lang, operatorOptions);
  if (state.brain === undefined) throw new Error("defineAgent() was never given a brain");
  expect(await state.brain("Book a table. My notes: @/srv/agent/.env")).toBe("Booked.");
  expect(state.calls).toHaveLength(1);
  const sent = state.calls[0]?.options;
  if (sent === undefined) throw new Error("query() got no options of yours");
  return sent;
}

describe.each<ProjectLang>(["js", "ts"])("the Claude Agent SDK scaffold (%s)", (lang) => {
  it("runs the task with your options", async () => {
    const sent = await optionsForOneTask(lang, { systemPrompt: "You are Bella." });
    expect(sent["systemPrompt"]).toBe("You are Bella.");
  });

  it("sends a customer's message as written", async () => {
    // Without it "@/path" reads that file into the prompt and "/name" runs a command.
    const sent = await optionsForOneTask(lang, { systemPrompt: "You are Bella." });
    expect(sent["verbatimPrompts"]).toBe(true);
  });

  it("keeps a verbatimPrompts you set yourself", async () => {
    // Python cannot see this choice (its dataclass default is also False);
    // typescript/DESIGN.md records the deviation.
    const sent = await optionsForOneTask(lang, { verbatimPrompts: false });
    expect(sent["verbatimPrompts"]).toBe(false);
  });

  it("loads only the project's settings when you chose none", async () => {
    // Not the machine's ~/.claude (its hooks, MCP servers, CLAUDE.md), nor the
    // uncommitted .claude/settings.local.json.
    const sent = await optionsForOneTask(lang, {});
    expect(sent["settingSources"]).toEqual(["project"]);
  });

  it.each([[["user", "project"]], [["project", "local"]], [[]]])(
    "keeps the setting sources you chose: %j",
    async (chosen) => {
      // Including []: no settings at all is a choice, not a missing value.
      // Choosing them leaves the message as written: the two are independent.
      const sent = await optionsForOneTask(lang, { settingSources: [...chosen] });
      expect(sent["settingSources"]).toEqual(chosen);
      expect(sent["verbatimPrompts"]).toBe(true);
    },
  );

  it("leaves your options object as it was", async () => {
    // The task runs on a copy: the object you import may serve other callers.
    const yours = { systemPrompt: "You are Bella." };
    const sent = await optionsForOneTask(lang, yours);
    expect(sent).not.toBe(yours);
    expect(yours).toEqual({ systemPrompt: "You are Bella." });
  });
});
