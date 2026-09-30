/**
 * The TypeScript entry file `gjallar init` writes has to compile in the
 * operator's project, not only run.
 *
 * `init.test.ts` gates the JavaScript variant on `node --check`. Nothing gated
 * the TypeScript one on a compiler, and the anthropic template failed
 * `tsc --noEmit` under `strict` in every project, ESM ones included: its key
 * comes from `process.env` as `string | undefined`, and the startup check does
 * not narrow it inside `async function handler`, a hoisted declaration that
 * TypeScript cannot assume runs after the check. No assertion on the rendered
 * text could see that; only a compiler can.
 *
 * So this runs this package's own `tsc` over every template whose file needs
 * nothing but the SDK, in one throwaway project set up the way a strict Node
 * project is. The other templates import their framework and the operator's
 * own module, and neither exists here. The two LangChain ones and the Claude
 * Agent SDK one compile against stand-ins for both: `LANGCHAIN_TYPES` and
 * `RUNNABLE`, `CLAUDE_AGENT_SDK_TYPES` and `CLAUDE_OPTION_FORMS`. One project,
 * because the SDK source and the libraries are most of the work: the templates
 * pay for them once, and tsc names the file of every error it prints.
 */

import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it } from "vitest";

import { ADAPTER_BASENAME, renderAdapter } from "../src/adapters.js";

const PACKAGE_ROOT = fileURLToPath(new URL("..", import.meta.url));
const TSC = createRequire(import.meta.url).resolve("typescript/bin/tsc");

/** Every template whose entry file imports nothing but the SDK. */
const SELF_CONTAINED = ["anthropic", "openai", "custom"] as const;

/** The templates that import `langchain` and the operator's Runnable or graph. */
const LANGCHAIN_TEMPLATES = ["langchain", "langgraph"] as const;

/**
 * The part of langchain's types (1.5.14, on @langchain/core 1.2) the LangChain
 * entry files use: `initChatModel` and the one call they make on the model it
 * resolves to, whose answer is an `AIMessageChunk` with a string `text` getter.
 * The real `fields` is `Partial<Record<string, any>>`. The real `invoke` takes
 * role/text pairs among much else, so a template that passes it anything else
 * has to be checked against the real types before this can say so.
 *
 * Written as a `.ts` file, not a `.d.ts`: `skipLibCheck` skips declaration
 * files, where a misspelt type name is `any` and lets every call through.
 */
const LANGCHAIN_TYPES = `
export declare function initChatModel(
  model: string,
  fields?: Record<string, unknown>,
): Promise<{
  invoke(input: [string, string][], options?: { timeout?: number }): Promise<{ text: string }>;
}>;
`;

/**
 * The operator's module, as the LangChain entry files import it: an export with
 * `invoke`, as a Runnable and a compiled graph both have. Of its options, the
 * files set only `configurable`. What it takes and what it answers are the
 * operator's own, so both are `unknown`: the file assumes a shape only where it
 * casts the answer, and everything after the cast is checked.
 */
const RUNNABLE = (name: string) => `export declare const ${name}: {
  invoke(input: unknown, options?: { configurable?: Record<string, unknown> }): Promise<unknown>;
};
`;

/**
 * The part of @anthropic-ai/claude-agent-sdk's types (0.3.285) the Claude
 * entry file uses, which this package does not depend on. It keeps what the
 * file's own types rest on: `Options` is an object type with no call
 * signature, so under `typeof yours === "function"` an export typed `Options`
 * narrows to `never` unless the file widens it first, and only the `"sdk"`
 * member of the MCP server union has an `instance`.
 *
 * Written as a `.ts` file, not a `.d.ts`: `skipLibCheck` skips declaration
 * files, where a misspelt type name is `any` and lets every call through.
 */
const CLAUDE_AGENT_SDK_TYPES = `
export type McpServerConfig =
  | { type?: "stdio"; command: string; args?: string[]; env?: Record<string, string> }
  | { type: "sse" | "http"; url: string; headers?: Record<string, string> }
  | { type: "sdk"; name: string; instance: { connect(transport: unknown): Promise<void> } };
export type Options = {
  abortController?: AbortController;
  continue?: boolean;
  env?: { [envVar: string]: string | undefined };
  forkSession?: boolean;
  maxTurns?: number;
  mcpServers?: Record<string, McpServerConfig>;
  model?: string;
  persistSession?: boolean;
  resume?: string;
  sessionId?: string;
  settingSources?: ("user" | "project" | "local")[];
  strictMcpConfig?: boolean;
  systemPrompt?: string;
  thinking?: { type: "adaptive" } | { type: "enabled"; budgetTokens?: number } | { type: "disabled" };
  tools?: string[];
  verbatimPrompts?: boolean;
};
type TextBlock = { type: "text"; text: string };
type ToolUseBlock = { type: "tool_use"; id: string; name: string; input: unknown };
export type SDKMessage =
  | { type: "assistant"; error?: "rate_limit" | "server_error" | "unknown"; message: { content: (TextBlock | ToolUseBlock)[] } }
  | { type: "result"; subtype: "success" | "error_max_turns"; is_error: boolean }
  | { type: "system"; subtype: "init"; session_id: string };
export declare function query(params: { prompt: string; options?: Options }): AsyncGenerator<SDKMessage, void>;
`;

/** Each form the Claude entry file takes the operator's options in. */
const CLAUDE_OPTION_FORMS = {
  object: (name: string) => `export const ${name}: Options = { systemPrompt: "You book tables." };`,
  function: (name: string) => `export const ${name} = (): Options => ({ systemPrompt: "You book tables." });`,
  "async-function": (name: string) =>
    `export const ${name} = async (): Promise<Options> => ({ systemPrompt: "You book tables." });`,
} as const;

const CLAUDE_DIRS = Object.keys(CLAUDE_OPTION_FORMS).map((form) => `claude-agent-sdk-${form}`);

const ENTRY_FILES = [...SELF_CONTAINED, ...LANGCHAIN_TEMPLATES, ...CLAUDE_DIRS].map(
  (dir) => `${dir}/${ADAPTER_BASENAME}.ts`,
);

/**
 * The bug report's settings, plus `noUncheckedIndexedAccess`, which both
 * `tsc --init` and this package's own tsconfig turn on. Each of them also holds
 * for the SDK's source: `paths` compiles it into the same program in place of
 * the published package, so nothing has to be built first.
 */
const TSCONFIG = {
  compilerOptions: {
    module: "nodenext",
    strict: true,
    noUncheckedIndexedAccess: true,
    types: ["node"],
    skipLibCheck: true,
    noEmit: true,
    paths: {
      "gjallar-sdk": [join(PACKAGE_ROOT, "src", "index.ts")],
      "@anthropic-ai/claude-agent-sdk": ["./claude-agent-sdk.ts"],
      langchain: ["./langchain.ts"],
    },
  },
  files: ENTRY_FILES,
};

/** Two capabilities, so the actions array holds both an `Action` and a bare id. */
const RENDER = {
  name: "Bella Italia",
  description: "Italian restaurant.",
  industry: "restaurant",
  capabilities: ["reservations", "menu"],
  lang: "ts",
} as const;

/**
 * The export the operator's TODO (1 of 2) imports, which their module has to
 * provide: their agent, or for Claude their options.
 */
function operatorExport(framework: string, entry: string): string {
  const name = /^import \{ (\w+) as myAgent \} from "\.\/YOUR_MODULE\.js";$/m.exec(entry)?.[1];
  if (name === undefined) throw new Error(`the ${framework} scaffold lost its import anchor`);
  return name;
}

let project: string | undefined;

afterEach(() => {
  if (project !== undefined) rmSync(project, { recursive: true, force: true });
  project = undefined;
});

describe("the TypeScript entry file gjallar init writes", () => {
  it(
    "compiles under strict for every template that needs only the SDK, the LangChain ones and the Claude one",
    () => {
      project = mkdtempSync(join(tmpdir(), "gjallar-tsc-"));
      // What init writes: it makes a `.ts` file ESM, where the entry's
      // top-level `await` and `import.meta` are legal.
      writeFileSync(join(project, "package.json"), JSON.stringify({ type: "module" }));
      writeFileSync(join(project, "tsconfig.json"), JSON.stringify(TSCONFIG));
      // @types/node, found where an operator's own install puts it.
      symlinkSync(join(PACKAGE_ROOT, "node_modules"), join(project, "node_modules"), "junction");
      for (const framework of SELF_CONTAINED) {
        mkdirSync(join(project, framework));
        writeFileSync(join(project, framework, `${ADAPTER_BASENAME}.ts`), renderAdapter(framework, RENDER));
      }
      writeFileSync(join(project, "langchain.ts"), LANGCHAIN_TYPES);
      for (const framework of LANGCHAIN_TEMPLATES) {
        const entry = renderAdapter(framework, RENDER);
        mkdirSync(join(project, framework));
        writeFileSync(join(project, framework, `${ADAPTER_BASENAME}.ts`), entry);
        writeFileSync(join(project, framework, "YOUR_MODULE.ts"), RUNNABLE(operatorExport(framework, entry)));
      }
      writeFileSync(join(project, "claude-agent-sdk.ts"), CLAUDE_AGENT_SDK_TYPES);
      const claude = renderAdapter("claude-agent-sdk", RENDER);
      const exported = operatorExport("Claude", claude);
      for (const [form, operatorOptions] of Object.entries(CLAUDE_OPTION_FORMS)) {
        const dir = join(project, `claude-agent-sdk-${form}`);
        mkdirSync(dir);
        writeFileSync(join(dir, `${ADAPTER_BASENAME}.ts`), claude);
        writeFileSync(
          join(dir, "YOUR_MODULE.ts"),
          `import type { Options } from "@anthropic-ai/claude-agent-sdk";\n${operatorOptions(exported)}\n`,
        );
      }

      const tsc = spawnSync(process.execPath, [TSC, "--pretty", "false"], {
        cwd: project,
        encoding: "utf8",
      });

      // Every error line opens with the template's directory, e.g.
      // "anthropic/gjallar_deploy.ts(41,5): error TS2769: ...".
      expect({ status: tsc.status, output: `${tsc.stdout}${tsc.stderr}` }).toEqual({
        status: 0,
        output: "",
      });
    },
    // One tsc run over the SDK source and @types/node: a few seconds on an
    // idle machine, many times that on a loaded CI runner.
    120_000,
  );
});
