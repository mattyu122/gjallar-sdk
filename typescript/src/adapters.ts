/**
 * Adapter templates for wrapping an EXISTING JavaScript agent with the SDK.
 *
 * These are single-file stubs the operator drops into an existing project.
 * Each template imports the user's framework, builds a minimal `handler` that
 * forwards `message: string -> string`, and hands it to `defineAgent()` as the
 * agent's `brain`.
 *
 * Port of the Python SDK's `adapters.py` + `_adapter_blocks.py`, retargeted at
 * the JavaScript ecosystem. The Python templates wrap Python frameworks (ADK,
 * CrewAI, Bedrock); wrapping those from Node is
 * meaningless, so the *structure* is ported — framework detection, a TODO'd
 * import of the operator's agent, a forwarding handler, an Action
 * scaffold, `publicUrl` from the environment — while the frameworks are the
 * JS ones. Every framework call below was confirmed against the vendor's
 * current documentation; none of them are guessed.
 *
 * Frameworks supported:
 *   - `mastra`            : `@mastra/core` — `agent.generate()` → `.text`
 *   - `langgraph`         : `@langchain/langgraph` — compiled graph `.invoke()`
 *   - `langchain`         : `langchain` / `@langchain/*` Runnable `.invoke()`
 *   - `vercel-ai`         : `ai` — `generateText()` → `.text`
 *   - `openai-agents`     : `@openai/agents` — `run()` → `.finalOutput`
 *   - `claude-agent-sdk`  : `@anthropic-ai/claude-agent-sdk` — `query()` stream
 *   - `custom`            : blank-slate handler with TODOs
 *
 * Choose-only entries (never auto-detected — see `CHOOSE_ONLY_FRAMEWORKS`):
 *   - `anthropic`         : the file IS the agent; the brain calls the Anthropic
 *                           Messages API with global `fetch`
 *   - `openai`            : same, against any OpenAI-compatible endpoint
 *   - `custom`            : as above
 *
 * `gjallar init` renders the same entry file through {@link renderAdapter}
 * and only adds the project files around it, so for one framework and the
 * same metadata the two commands produce byte-identical entry files (the
 * parity suite pins this).
 *
 * Design note (inherited from Python): the templates emit only the metadata
 * the runtime actually needs (name, description, industry, actions, brain,
 * publicUrl). Rich listing metadata is collected at REGISTRATION time in the
 * Gjallar console, not at deploy time in code — so the generated file stays
 * minimal forever. Do not re-introduce an optional-kwargs hint here without a
 * strong product reason: a value that can be set nowhere else.
 *
 * `evalLlm: evalLlmFrom(ask, actions)` clears that bar (0.31.0) on every
 * template whose handler runs tools. Without it Gjallar's "can you do this?"
 * question reaches that handler and the tools run on the question's own words;
 * five of six production agents did. `ask` is one plain call on the
 * framework's own model client, and a function is code, not listing metadata.
 * The standalone brains are already that one plain call, and `custom` echoes,
 * so neither gets one.
 */

import type { ProjectLang } from "./project-detection.js";

/** Base filename of the generated adapter (extension comes from the project). */
export const ADAPTER_BASENAME = "gjallar_deploy";

/** npm package the generated file imports the SDK from. */
const SDK_PACKAGE = "gjallar-sdk";

/** Local identifier every template binds the operator's agent to. */
const AGENT_BINDING = "myAgent";

export type FrameworkId =
  | "mastra"
  | "langgraph"
  | "langchain"
  | "vercel-ai"
  | "openai-agents"
  | "claude-agent-sdk"
  | "anthropic"
  | "openai"
  | "custom";

export interface AdapterContext {
  /** Agent display name (goes on the card). */
  name: string;
  /** One-line description (goes on the card). */
  description: string;
  /** Free-form industry term (goes on the card). */
  industry: string;
  /** Declared capability ids; the first becomes a full `Action`. */
  capabilities: readonly string[];
  /** Emit TypeScript (type annotations + casts) or plain JavaScript. */
  lang: ProjectLang;
}

interface AdapterSpec {
  id: FrameworkId;
  /** Human label used in the doc comment and CLI banners. */
  label: string;
  /** npm packages the emitted file imports besides the SDK. */
  packages: readonly string[];
  /** Doc-comment body, one line per entry. */
  header: readonly string[];
  /** Framework import lines placed above the operator's agent import. */
  imports: readonly string[];
  /** Type-only framework imports, emitted in the TypeScript variant only. */
  typeImports?: readonly string[];
  /**
   * The operator's own agent import, or `null` for a standalone template
   * (`anthropic`, `openai`) where there is no existing agent: the file IS the
   * agent, so an import anchor would point at nothing.
   */
  agentImport: AgentImport | null;
  /**
   * Environment variable the generated file reads at startup, or `null`.
   * `init` threads it into the README, `.env.example` and the next-steps
   * banner so the operator is told exactly what to export.
   */
  envKey: string | null;
  /** `true` when the handler takes (and uses) the `ctx` argument. */
  usesContext: boolean;
  /**
   * Module-level declarations placed between the imports and the handler:
   * the standalone templates' API key check and system prompt, the Claude
   * Agent SDK template's `forCustomers()`.
   */
  prelude?(name: string, lang: ProjectLang): readonly string[];
  /**
   * The handler body. Returns lines already indented two spaces. `lang` lets a
   * template add a TypeScript cast where the framework's return shape is
   * intentionally read loosely.
   */
  body(lang: ProjectLang): readonly string[];
  /**
   * The body of `ask(system, prompt)`, for a template whose handler runs
   * tools: one plain call on the framework's own model client, with no tools
   * and its own timeout. Indented like `body`. The renderer wires it as
   * `evalLlm: evalLlmFrom(ask, actions)`, so Gjallar's "can you do this?"
   * question never reaches the handler. Absent for the standalone templates,
   * whose brain is already that one plain call, and for `custom`, which echoes.
   */
  ask?(lang: ProjectLang): readonly string[];
}

interface AgentImport {
  /** What the operator must point the TODO import at. */
  target: string;
  /** A realistic example import line for the TODO block. */
  example: string;
  /**
   * `false` for `custom`, whose handler never references the operator's agent
   * — a live broken import there is pure friction. Framework templates keep
   * the import live so the failure is an obvious `ERR_MODULE_NOT_FOUND`
   * instead of a puzzling `myAgent is not defined`.
   */
  live: boolean;
}

// ---------------------------------------------------------------------------
// Rendering helpers
// ---------------------------------------------------------------------------

/** A JS/TS string literal for `value` (JSON string syntax is a JS subset). */
function lit(value: string): string {
  return JSON.stringify(value);
}

/** `(expr) as T` in TypeScript, bare `expr` in JavaScript. */
function cast(lang: ProjectLang, expr: string, type: string): string {
  return lang === "ts" ? `(${expr}) as ${type}` : expr;
}

function docComment(lines: readonly string[]): string[] {
  return ["/**", ...lines.map((l) => (l === "" ? " *" : ` * ${l}`)), " */"];
}

function commentBlock(lines: readonly string[]): string[] {
  return lines.map((l) => (l === "" ? "//" : `// ${l}`));
}

/** Slug used for the `// agent: <slug>` marker (ports Python's `_slug`). */
export function slugify(name: string): string {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return slug === "" ? "agent" : slug;
}

// ---------------------------------------------------------------------------
// Framework templates
// ---------------------------------------------------------------------------

/**
 * `ask` for both LangChain templates. A compiled graph or a Runnable exposes
 * no model of its own, so LangChain's `initChatModel` builds one. Needs the
 * `langchain` and `@langchain/openai` packages both specs list.
 */
function langchainAsk(): readonly string[] {
  return [
    '  // A plain chat model: no graph, no tools. Any "provider:model" id works',
    "  // with that provider's @langchain package installed and its key set; this",
    "  // one needs @langchain/openai and OPENAI_API_KEY.",
    '  const model = await initChatModel("openai:gpt-4o-mini", { maxRetries: 0 });',
    "  const reply = await model.invoke(",
    '    [["system", system], ["user", prompt]],',
    "    { timeout: 10_000 }, // a deadline for the whole call",
    "  );",
    "  return reply.text;",
  ];
}

const MASTRA: AdapterSpec = {
  id: "mastra",
  label: "a Mastra agent",
  packages: ["@mastra/core"],
  header: [
    "Wraps an existing Mastra agent so it speaks Gjallar. Your agent stays",
    "unchanged — this adapter imports it and forwards calls.",
  ],
  imports: ['import { Agent } from "@mastra/core/agent";'],
  agentImport: {
    target: "your existing Mastra agent",
    example: 'import { supportAgent as myAgent } from "./src/agents/support.js";',
    live: true,
  },
  envKey: null,
  usesContext: false,
  body: (lang) => [
    "  // Mastra agents answer with `.generate()`; the final reply is `.text`.",
    "  // If your agent uses Mastra memory, pass its thread options as the",
    "  // second argument — add `ctx` as a second handler parameter to get",
    "  // a stable per-conversation id to key it on.",
    `  const result = ${cast(lang, `await ${AGENT_BINDING}.generate(message)`, "{ text?: string }")};`,
    '  return result.text || "(no response)";',
  ],
  ask: () => [
    "  // A fresh agent on your agent's model: none of its tools, memory or",
    "  // processors come with it.",
    "  const evaluator = new Agent({",
    '    id: "gjallar-self-evaluation",',
    '    name: "gjallar-self-evaluation",',
    "    instructions: system,",
    `    model: await ${AGENT_BINDING}.getModel(),`,
    "  });",
    "  const { text, finishReason } = await evaluator.generate(prompt, {",
    "    maxSteps: 1, // a stray tool call must not buy a second model call",
    "    abortSignal: AbortSignal.timeout(10_000),",
    "  });",
    "  // Mastra resolves, rather than rejects, when the timeout aborts the call.",
    '  if (finishReason === "aborted") throw new Error("self-evaluation timed out");',
    "  return text;",
  ],
};

const LANGGRAPH: AdapterSpec = {
  id: "langgraph",
  label: "a LangGraph agent",
  packages: ["@langchain/langgraph", "langchain", "@langchain/openai"],
  header: [
    "Wraps an existing compiled LangGraph so it speaks Gjallar. Your graph",
    "stays unchanged.",
  ],
  imports: ['import { initChatModel } from "langchain";'],
  agentImport: {
    target: "your compiled LangGraph workflow",
    example: 'import { graph as myAgent } from "./src/graph.js";',
    live: true,
  },
  envKey: null,
  usesContext: true,
  body: (lang) => [
    "  // A checkpointer-backed graph keys its memory off `thread_id`; reusing",
    "  // Gjallar's ctx id is what makes multi-turn conversations work.",
    "  const config = { configurable: { thread_id: ctx.contextId } };",
    `  const state = ${cast(
      lang,
      `await ${AGENT_BINDING}.invoke(\n    { messages: [{ role: "user", content: message }] },\n    config,\n  )`,
      "{ messages?: { text?: unknown; content?: unknown }[] }",
    )};`,
    "  // Graph state shapes vary — adjust this if your graph keeps its",
    "  // conversation under a key other than `messages`.",
    "  const messages = state?.messages ?? [];",
    "  const last = messages[messages.length - 1];",
    "  // A message's `.content` can be a list of blocks (OpenAI's Responses API,",
    "  // Anthropic's thinking); its `.text` joins the text ones. A plain object",
    "  // has only `.content`. With no text, as when the graph stops on a tool",
    "  // call, the customer gets no tool arguments.",
    "  const text = last?.text ?? last?.content;",
    '  return typeof text === "string" && text !== "" ? text : "(no response)";',
  ],
  ask: langchainAsk,
};

const LANGCHAIN: AdapterSpec = {
  id: "langchain",
  label: "a LangChain agent",
  packages: ["@langchain/core", "langchain", "@langchain/openai"],
  header: [
    "Wraps an existing LangChain Runnable — a chain, a chat model, an agent",
    "executor — so it speaks Gjallar. Your chain stays unchanged.",
  ],
  imports: ['import { initChatModel } from "langchain";'],
  agentImport: {
    target: "your existing LangChain Runnable",
    example: 'import { chain as myAgent } from "./src/chain.js";',
    live: true,
  },
  envKey: null,
  usesContext: true,
  body: (lang) => [
    "  // One process answers every customer, so keep memory per conversation.",
    "  // `config` carries this conversation's id under both keys LangChain reads:",
    "  // `sessionId` for RunnableWithMessageHistory, `thread_id` for a checkpointer.",
    "  // Never give the chain a memory of its own (`memory: new BufferMemory()` on",
    "  // a classic chain or AgentExecutor): every customer shares that one memory",
    "  // and reads what the others said.",
    "  const config = { configurable: { sessionId: ctx.contextId, thread_id: ctx.contextId } };",
    "  // Every LangChain Runnable speaks `.invoke()`. Pass what yours expects:",
    "  // a bare string for a chat model, `{ input: message }` for a classic chain",
    '  // or AgentExecutor, `{ messages: [{ role: "user", content: message }] }`',
    "  // for langchain's createAgent.",
    `  const result = ${cast(
      lang,
      `await ${AGENT_BINDING}.invoke(message, config)`,
      [
        "",
        "    | string",
        "    | {",
        "        messages?: { text?: unknown; content?: unknown }[];",
        "        text?: unknown;",
        "        content?: unknown;",
        "        output?: unknown;",
        "        response?: unknown;",
        "        answer?: unknown;",
        "      }",
      ].join("\n"),
    )};`,
    '  if (typeof result === "string") return result;',
    "  // createAgent answers with its state: the whole thread so far, tool calls",
    "  // and their results included. The reply is the thread's last message.",
    "  const messages = result?.messages;",
    "  const reply = Array.isArray(messages) ? messages[messages.length - 1] : result;",
    "  // A message → `.text` (`.content` can be a list of blocks); LLMChain →",
    "  // `.text`; AgentExecutor → `.output`; ConversationChain → `.response`;",
    "  // createRetrievalChain → `.answer`, without the documents it retrieved.",
    "  const out =",
    "    reply?.text ?? reply?.content ?? result?.output ?? result?.response ?? result?.answer;",
    "  // With no text, as when the agent stops on a tool call for a person to",
    "  // approve, or when your Runnable answers in a shape not read above, the",
    '  // customer gets "(no response)", never the object: its tool arguments,',
    "  // and whatever else it holds, are yours.",
    '  return typeof out === "string" && out !== "" ? out : "(no response)";',
  ],
  ask: langchainAsk,
};

const VERCEL_AI: AdapterSpec = {
  id: "vercel-ai",
  label: "an AI SDK (Vercel) agent",
  packages: ["ai"],
  header: [
    "Wraps an existing AI SDK model/config so it speaks Gjallar. Everything",
    "you already pass to `generateText` (system prompt, tools, stopWhen, ...)",
    "goes in the call below — the rest of your project stays unchanged.",
  ],
  imports: ['import { generateText } from "ai";'],
  agentImport: {
    target: "your configured AI SDK model",
    example: 'import { model as myAgent } from "./src/model.js";',
    live: true,
  },
  envKey: null,
  usesContext: false,
  body: (lang) => [
    "  // `myAgent` is your configured model (e.g. `openai(\"gpt-4o\")`). Add",
    "  // `system`, `tools`, ... here exactly as you do elsewhere.",
    `  const result = ${cast(
      lang,
      `await generateText({\n    model: ${AGENT_BINDING},\n    prompt: message,\n  })`,
      "{ text?: string }",
    )};`,
    '  return result.text || "(no response)";',
  ],
  ask: () => [
    "  // Your model, without the tools the handler above may give it.",
    "  const { text } = await generateText({",
    `    model: ${AGENT_BINDING},`,
    "    system, // ai 7 prefers `instructions`, which ai 5 and 6 would ignore",
    "    prompt,",
    "    maxRetries: 0,",
    "    abortSignal: AbortSignal.timeout(10_000),",
    "  });",
    "  return text;",
  ],
};

const OPENAI_AGENTS: AdapterSpec = {
  id: "openai-agents",
  label: "an OpenAI Agents SDK agent",
  packages: ["@openai/agents"],
  header: [
    "Wraps an existing `@openai/agents` Agent so it speaks Gjallar. Your agent",
    "stays unchanged — this adapter imports it and forwards calls to `run()`.",
  ],
  imports: ['import { Agent, Runner, run } from "@openai/agents";'],
  agentImport: {
    target: "your existing OpenAI Agents SDK agent",
    example: 'import { triageAgent as myAgent } from "./src/agent.js";',
    live: true,
  },
  envKey: null,
  usesContext: false,
  body: (lang) => [
    `  const result = ${cast(
      lang,
      `await run(${AGENT_BINDING}, message)`,
      "{ finalOutput?: unknown }",
    )};`,
    "  // `finalOutput` is a string unless the agent declares an `outputType`.",
    "  const out = result.finalOutput;",
    '  if (typeof out === "string" && out !== "") return out;',
    '  return out === undefined || out === null ? "(no response)" : JSON.stringify(out);',
  ],
  ask: () => [
    "  // A fresh agent on your agent's model: none of its tools, handoffs or",
    "  // output type come with it, and no trace per evaluation in your dashboard.",
    "  const evaluator = new Agent({",
    '    name: "self-evaluation",',
    "    instructions: system,",
    `    model: ${AGENT_BINDING}.model,`,
    "  });",
    "  const result = await new Runner({ tracingDisabled: true }).run(evaluator, prompt, {",
    "    maxTurns: 1, // a reply with no message must not buy nine more model calls",
    "    signal: AbortSignal.timeout(10_000),",
    "  });",
    '  return String(result.finalOutput ?? "");',
  ],
};

const CLAUDE_AGENT_SDK: AdapterSpec = {
  id: "claude-agent-sdk",
  label: "a Claude Agent SDK agent",
  packages: ["@anthropic-ai/claude-agent-sdk"],
  header: [
    "Wraps the Claude Agent SDK's one-shot `query()` so it speaks Gjallar.",
    "`myAgent` is your Options object (system prompt, allowed tools, model), or",
    "a function that builds it for each task: see `optionsForTask()` below.",
    "Every task runs on a copy that `forCustomers()` makes fit for a customer's",
    "text. With no Options of your own, replace the import with",
    "`const myAgent = {};`. Needs @anthropic-ai/claude-agent-sdk 0.3.280 or later.",
  ],
  imports: ['import { query } from "@anthropic-ai/claude-agent-sdk";'],
  typeImports: ['import type { Options } from "@anthropic-ai/claude-agent-sdk";'],
  agentImport: {
    target: "your existing Claude Agent SDK options",
    example: 'import { options as myAgent } from "./src/agent.js";',
    live: true,
  },
  envKey: null,
  usesContext: false,
  prelude: (_name, lang) => [
    ...docComment(["A copy of your options for a customer's message, with two defaults."]),
    lang === "ts"
      ? "function forCustomers(options: Options): Options {"
      : "function forCustomers(options) {",
    "  return {",
    "    ...options,",
    '    // Without it, "@/any/path" in a message puts that file in the prompt and',
    '    // a message starting with "/" runs your slash command. A value you set',
    lang === "ts"
      ? "    // yourself wins. With an SDK before 0.3.280 this line does not compile."
      : "    // yourself wins. SDK versions before 0.3.280 silently ignore it.",
    "    verbatimPrompts: options.verbatimPrompts ?? true,",
    "    // Unless you chose: your project's own .claude/settings.json, CLAUDE.md,",
    "    // skills and .mcp.json, not this machine's ~/.claude (its hooks, MCP",
    "    // servers and CLAUDE.md) or the uncommitted .claude/settings.local.json.",
    '    settingSources: options.settingSources ?? ["project"],',
    "  };",
    "}",
    "",
    ...docComment([
      "The options for one task: `yours` itself, or what it builds if it is a",
      "function. Tasks run side by side, and an in-process MCP server from",
      "`createSdkMcpServer()` serves one query at a time: a task that overlaps",
      "another would run without that server's tools, and only a debug-level log",
      "would say so. If your options hold one, an `abortController` or a",
      "`sessionId`, make `myAgent` a function that builds them, so each task gets",
      "its own.",
    ]),
    // A parameter, not a local: TypeScript narrows `const yours: A | B = myAgent`
    // back to the type of `myAgent`, and `yours()` on an Options export would not
    // compile. Each call passes `myAgent`, checked against the union there.
    ...(lang === "ts"
      ? [
          "async function optionsForTask(",
          "  yours: Options | (() => Options | Promise<Options>),",
          "): Promise<Options> {",
        ]
      : ["async function optionsForTask(yours) {"]),
    '  return typeof yours === "function" ? yours() : yours;',
    "}",
    "",
    ...docComment([
      "Stops the agent at startup if its options cannot serve tasks side by side.",
      "`first` and `second` are the options two tasks would get.",
    ]),
    lang === "ts"
      ? "function checkOptionsPerTask(first: Options, second: Options): void {"
      : "function checkOptionsPerTask(first, second) {",
    '  if (typeof first !== "object" || first === null) {',
    '    throw new Error("myAgent must be your Options object, or a function that returns one.");',
    "  }",
    "  for (const [name, server] of Object.entries(first.mcpServers ?? {})) {",
    "    const other = second.mcpServers?.[name];",
    '    if (server.type === "sdk" && other?.type === "sdk" && server.instance === other.instance) {',
    "      throw new Error(",
    "        `mcpServers.${name} is one in-process server for every task, and it serves one query ` +",
    '          "at a time: a task that overlaps another would run without its tools. Make myAgent " +',
    '          "a function that builds your options, calling createSdkMcpServer() inside it.",',
    "      );",
    "    }",
    "  }",
    "  if (first.abortController && first.abortController === second.abortController) {",
    "    throw new Error(",
    '      "abortController is one controller for every task: aborting it would fail every task " +',
    '        "in flight, and every one after. Leave it out, or make myAgent a function that " +',
    '        "creates one per task.",',
    "    );",
    "  }",
    "  if (first.continue) {",
    "    throw new Error(",
    '      "continue: true would start each task from the most recent conversation here, the " +',
    "        \"previous customer's. Leave it out.\",",
    "    );",
    "  }",
    "  if (first.resume && !first.forkSession) {",
    "    throw new Error(",
    '      "resume would put every customer in that one conversation. Add forkSession: true " +',
    '        "to start each task from a copy of it.",',
    "    );",
    "  }",
    "  if (first.sessionId && first.sessionId === second.sessionId) {",
    "    throw new Error(",
    '      "sessionId names one session for every task, and each after the first would fail: " +',
    "        '\"already in use\". Leave it out, or make myAgent a function that makes one per task.',",
    "    );",
    "  }",
    "}",
    "",
    `checkOptionsPerTask(await optionsForTask(${AGENT_BINDING}), await optionsForTask(${AGENT_BINDING}));`,
  ],
  body: (lang) => [
    "  // Stream the one-shot query and collect the assistant's text blocks.",
    `  const parts${lang === "ts" ? ": string[]" : ""} = [];`,
    "  for await (const msg of query({",
    "    prompt: message,",
    `    options: forCustomers(await optionsForTask(${AGENT_BINDING})),`,
    "  })) {",
    '    if (msg.type !== "assistant") continue;',
    "    for (const block of msg.message.content) {",
    '      if (block.type === "text") parts.push(block.text);',
    "    }",
    "  }",
    '  return parts.join("") || "(no response)";',
  ],
  ask: () => [
    "  // Claude Code with every part a customer's text must not reach turned off.",
    "  const abortController = new AbortController();",
    "  const timer = setTimeout(() => abortController.abort(), 10_000);",
    "  try {",
    '    let text = "";',
    "    for await (const msg of query({",
    "      prompt,",
    "      options: {",
    "        systemPrompt: system,",
    '        model: "haiku",',
    '        thinking: { type: "disabled" },',
    "        tools: [], // no tools at all; allowedTools: [] would leave every one on",
    "        maxTurns: 1, // one model call: a refused tool call must not loop",
    "        settingSources: [], // none of your settings, hooks, CLAUDE.md or skills",
    "        strictMcpConfig: true, // none of your MCP servers",
    '        verbatimPrompts: true, // "@/some/path" in the task is text, not a file read',
    "        persistSession: false,",
    "        abortController,",
    "        env: {",
    "          ...process.env, // env replaces the CLI's environment, so keep yours",
    "          // No background call repeating the prompt, no retries, and the",
    "          // CLI's own timeout inside this one.",
    '          CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",',
    '          CLAUDE_CODE_MAX_RETRIES: "0",',
    '          API_TIMEOUT_MS: "8000",',
    "        },",
    "      },",
    "    })) {",
    '      if (msg.type === "assistant") {',
    "        // A failed API call arrives as assistant text.",
    "        if (msg.error) throw new Error(`model call failed: ${msg.error}`);",
    "        for (const block of msg.message.content) {",
    '          if (block.type === "text") text += block.text;',
    "        }",
    '      } else if (msg.type === "result" && msg.is_error) {',
    "        throw new Error(`model call failed: ${msg.subtype}`);",
    "      }",
    "    }",
    "    return text;",
    "  } finally {",
    "    clearTimeout(timer);",
    "  }",
  ],
};

const CUSTOM: AdapterSpec = {
  id: "custom",
  label: "a custom agent",
  packages: [],
  header: [
    "Fill in the handler body. Anything works: call an LLM directly, drive a",
    "framework, hit an internal service. It must return a string.",
  ],
  imports: [],
  agentImport: {
    target: "your existing agent",
    example: 'import { agent as myAgent } from "./src/agent.js";',
    live: false,
  },
  envKey: null,
  usesContext: true,
  body: () => [
    "  // TODO: replace with your agent invocation.",
    "  //   message         the user's text",
    "  //   ctx.contextId      conversation id, stable across turns",
    "  //   ctx.taskId  per-request id",
    "  return `You said: ${message}`;",
  ],
};

// ---------------------------------------------------------------------------
// Standalone templates — no agent to wrap; the file IS the agent
// ---------------------------------------------------------------------------
//
// These are what `gjallar init` used to emit as `main.js`. This SDK ships no
// LLM helper (`llm.py` is out of the port's scope — see DESIGN.md), so the
// brain calls the provider's HTTP API with global `fetch`: same wire shapes
// and default models as Python's `claude()` / `openai()`, nothing to install
// beyond the SDK itself.

/**
 * The system-prompt placeholder. It follows `init`'s convention — a value
 * starting with `TODO:` is a value still owed by the operator — rather than
 * the numbered `TODO (n of m)` used for the file's structural edits, because
 * this one is a field to write, not a line to fix.
 */
function systemPromptTodo(name: string): string {
  return `TODO: You are ${name}. Add 2-3 sentences on this agent's role and key constraints.`;
}

/**
 * The `const SYSTEM = ...` declaration with its teaching comment. Only the
 * standalone templates get one, and the reason is structural: every other
 * template forwards to an agent the operator already configured elsewhere,
 * so a prompt written here would be dead text at best and a silent override
 * at worst. A standalone file has no such agent — this string is the whole
 * personality of what gets published.
 */
function renderSystemPrompt(name: string): string[] {
  return [
    ...commentBlock([
      "The LLM's system prompt — shapes every response. 2-3 sentences,",
      "specific to this agent's role and key constraints. There is no agent",
      "of your own behind this file, so nothing else decides how it answers:",
      "this string is the whole personality you are publishing.",
    ]),
    `const SYSTEM = ${lit(systemPromptTodo(name))};`,
  ];
}

/**
 * The startup check on the provider key. `?? ""` is for the TypeScript
 * variant: the handler that sends the key is a hoisted `function`
 * declaration, which TypeScript cannot assume runs after this check, so a bare
 * `process.env` read stays `string | undefined` inside it and `fetch` rejects
 * it as a header. At runtime it is inert: an unset key becomes `""`, which the
 * check rejects like any empty one.
 */
function renderApiKeyGuard(envKey: string, hint: string): string[] {
  return [
    `// ${hint} \`export ${envKey}=...\` before running.`,
    `const ${envKey} = process.env[${lit(envKey)}] ?? "";`,
    `if (!${envKey}) {`,
    `  throw new Error(${lit(`${envKey} is not set — export it before starting the agent.`)});`,
    "}",
  ];
}

const ANTHROPIC: AdapterSpec = {
  id: "anthropic",
  label: "an agent backed by Anthropic",
  packages: [],
  header: [
    "There is no existing agent to wrap: this file IS the agent. The brain",
    "calls the Anthropic Messages API directly with global `fetch` — one API",
    "key, nothing to install beyond the SDK itself.",
    "",
    "Because there is no agent behind this file, its `SYSTEM` prompt is this",
    "agent's whole personality. Any value starting with `TODO:` is still owed.",
  ],
  imports: [],
  agentImport: null,
  envKey: "ANTHROPIC_API_KEY",
  usesContext: false,
  prelude: (name) => [
    ...renderApiKeyGuard("ANTHROPIC_API_KEY", "Your Anthropic API key."),
    "",
    ...renderSystemPrompt(name),
  ],
  body: (lang) => [
    '  const response = await fetch("https://api.anthropic.com/v1/messages", {',
    '    method: "POST",',
    "    headers: {",
    '      "content-type": "application/json",',
    '      "x-api-key": ANTHROPIC_API_KEY,',
    '      "anthropic-version": "2023-06-01",',
    "    },",
    "    body: JSON.stringify({",
    '      model: "claude-sonnet-4-5",',
    "      max_tokens: 1024,",
    "      system: SYSTEM,",
    '      messages: [{ role: "user", content: message }],',
    "    }),",
    "    signal: AbortSignal.timeout(25000),",
    "  });",
    "  if (!response.ok) {",
    "    throw new Error(`anthropic ${response.status}: ${await response.text()}`);",
    "  }",
    `  const data = ${cast(lang, "await response.json()", "{ content?: { type: string; text?: string }[] }")};`,
    "  const text = (data.content ?? [])",
    '    .filter((block) => block.type === "text")',
    "    .map((block) => block.text)",
    '    .join("");',
    '  return text || "(no response)";',
  ],
};

const OPENAI: AdapterSpec = {
  id: "openai",
  label: "an agent backed by OpenAI",
  packages: [],
  header: [
    "There is no existing agent to wrap: this file IS the agent. The brain",
    "calls the Chat Completions API directly with global `fetch`. `BASE_URL`",
    "points at any OpenAI-compatible provider (Groq, Together, OpenRouter,",
    "Ollama in OpenAI mode, ...) — the wire shape is identical.",
    "",
    "Because there is no agent behind this file, its `SYSTEM` prompt is this",
    "agent's whole personality. Any value starting with `TODO:` is still owed.",
  ],
  imports: [],
  agentImport: null,
  envKey: "OPENAI_API_KEY",
  usesContext: false,
  prelude: (name) => [
    ...renderApiKeyGuard("OPENAI_API_KEY", "Your OpenAI API key."),
    'const BASE_URL = process.env["OPENAI_BASE_URL"] ?? "https://api.openai.com/v1";',
    "",
    ...renderSystemPrompt(name),
  ],
  body: (lang) => [
    '  const response = await fetch(`${BASE_URL.replace(/\\/+$/, "")}/chat/completions`, {',
    '    method: "POST",',
    "    headers: {",
    '      "content-type": "application/json",',
    "      authorization: `Bearer ${OPENAI_API_KEY}`,",
    "    },",
    "    body: JSON.stringify({",
    '      model: "gpt-4o-mini",',
    "      max_tokens: 1024,",
    "      messages: [",
    '        { role: "system", content: SYSTEM },',
    '        { role: "user", content: message },',
    "      ],",
    "    }),",
    "    signal: AbortSignal.timeout(25000),",
    "  });",
    "  if (!response.ok) {",
    "    throw new Error(`openai ${response.status}: ${await response.text()}`);",
    "  }",
    `  const data = ${cast(lang, "await response.json()", "{ choices?: { message?: { content?: string } }[] }")};`,
    '  return data.choices?.[0]?.message?.content || "(no response)";',
  ],
};

export const ADAPTER_TEMPLATES: Readonly<Record<FrameworkId, AdapterSpec>> = {
  mastra: MASTRA,
  langgraph: LANGGRAPH,
  langchain: LANGCHAIN,
  "vercel-ai": VERCEL_AI,
  "openai-agents": OPENAI_AGENTS,
  "claude-agent-sdk": CLAUDE_AGENT_SDK,
  anthropic: ANTHROPIC,
  openai: OPENAI,
  custom: CUSTOM,
};

export const SUPPORTED_FRAMEWORKS: readonly FrameworkId[] = Object.keys(
  ADAPTER_TEMPLATES,
) as FrameworkId[];

/**
 * Table keys an operator must ask for by name. Auto-detection never returns
 * one: there is no dependency or import that means "this project is an
 * anthropic agent" — `openai` in `package.json` is a client library, not a
 * framework — and `custom` is the fallback, not a detection.
 */
export const CHOOSE_ONLY_FRAMEWORKS: ReadonlySet<FrameworkId> = new Set<FrameworkId>([
  "anthropic",
  "openai",
  "custom",
]);

export function isSupportedFramework(value: string): value is FrameworkId {
  return Object.prototype.hasOwnProperty.call(ADAPTER_TEMPLATES, value);
}

/** The env var the generated file reads, or `null` when it reads none. */
export function frameworkEnvKey(framework: FrameworkId): string | null {
  return ADAPTER_TEMPLATES[framework].envKey;
}

/**
 * Framework names that exist in the *Python* `gjallar` SDK only. Operators
 * migrating between the two SDKs (or copying a command from the Python docs)
 * get a specific answer instead of a flat "unknown framework" — the same
 * courtesy Python extends for its own removed `--framework http`.
 */
export const PYTHON_ONLY_FRAMEWORKS: Readonly<Record<string, string>> = {
  adk: "google-adk",
  "google-adk": "google-adk",
  "google-adk-handler": "google-adk",
  crewai: "crewai",
  bedrock: "bedrock",
};

// ---------------------------------------------------------------------------
// Import block (ports `_adapter_blocks._render_agent_import_block`)
// ---------------------------------------------------------------------------

/**
 * The "replace this" anchor for the operator's own agent import.
 *
 * Deviation from Python: no `sys.path` bootstrap. Python needs one because
 * sibling imports break under `python -m` / `runpy`; Node resolves relative
 * specifiers against the importing file's own URL under every launch mode, so
 * there is nothing to bootstrap.
 */
export function renderAgentImportBlock(framework: FrameworkId, lang: ProjectLang): string {
  const spec = ADAPTER_TEMPLATES[framework];
  if (spec.agentImport === null) return "";
  const lines = [
    `TODO (1 of 2): point this import at ${spec.agentImport.target}.`,
    "Example:",
    `    ${spec.agentImport.example}`,
  ];
  if (lang === "ts") {
    lines.push(
      "(TypeScript: NodeNext resolution wants the compiled `.js` specifier",
      " even when the file on disk is `.ts`.)",
    );
  }
  const importLine = `import { YOUR_EXPORT as ${AGENT_BINDING} } from "./YOUR_MODULE.js";`;
  return [
    ...commentBlock(lines),
    spec.agentImport.live ? importLine : `// ${importLine}`,
  ].join("\n");
}

// ---------------------------------------------------------------------------
// Action scaffold
// ---------------------------------------------------------------------------

const PLACEHOLDER_CAPABILITY = "your_capability_id";

/**
 * Declared capabilities, with the first one grown into a full `Action`.
 *
 * The `probe: new Probe({...})` block this used to emit was removed in 0.20.0
 * along with `Probe` itself. It wrote an unsatisfiable TODO into the
 * operator's own repo for the sole purpose of making `publish` refuse until
 * they edited it — a gate that inconvenienced honest operators and stopped
 * nobody, since the operator wrote the answer key too.
 *
 * What remains carries real weight, but not the weight this comment used to
 * claim. Per-capability `description` and `tags` are embedded in their own
 * rows and read only while scoring agents a card-level search already
 * returned. The text that decides whether an agent enters that candidate pool
 * is the AGENT-level `description`. The comment emitted below says so,
 * because it is written into the operator's own repository and will outlive
 * any doc page we publish.
 */
function renderActions(capabilities: readonly string[]): string[] {
  const ids = capabilities.length > 0 ? capabilities : [PLACEHOLDER_CAPABILITY];
  const [first, ...rest] = ids as [string, ...string[]];
  return [
    ...commentBlock([
      "What this agent can do. Two fields, two different jobs.",
      "",
      "The agent-level `description` in defineAgent() below is the text a",
      "customer's question is matched against — it is what decides whether",
      "you are found at all. The per-capability `description` and `tags`",
      'here are embedded separately as "name. description. tags" and read',
      "while scoring agents that search already returned: they can raise",
      "your score once you are a candidate, they cannot make you one. A",
      "bare id on its own embeds as one title-cased word and adds almost",
      "nothing either way.",
      "",
      "These are your own claim about what this agent does, shown to people",
      "as your claim. The network does not verify or rate them — the person",
      "reading them decides whether to use you.",
    ]),
    "const actions = [",
    "  new Action({",
    `    id: ${lit(first)},`,
    "    // TODO (2 of 2): fill in both. The note beside each field is what",
    "    // belongs in it.",
    `    description: ${lit(`TODO: what ${first} does, in your customer's words`)}, // 1-2 sentences, e.g. "Book, change or cancel a table"`,
    `    tags: [${lit("TODO: a search term")}, ${lit("TODO: another")}], // 3-6 terms a customer would type, e.g. "booking", "table"`,
    "  }),",
    ...rest.map((id) => `  ${lit(id)}, // TODO: grow into an Action like the one above so it can be found`),
    "];",
  ];
}

// ---------------------------------------------------------------------------
// Whole-file rendering
// ---------------------------------------------------------------------------

function renderHandlerSignature(spec: AdapterSpec, lang: ProjectLang): string {
  if (lang !== "ts") {
    return spec.usesContext
      ? "async function handler(message, ctx) {"
      : "async function handler(message) {";
  }
  return spec.usesContext
    ? "async function handler(message: string, ctx: AgentContext): Promise<string> {"
    : "async function handler(message: string): Promise<string> {";
}

function renderAskSignature(lang: ProjectLang): string {
  return lang === "ts"
    ? "async function ask(system: string, prompt: string): Promise<string> {"
    : "async function ask(system, prompt) {";
}

function renderSdkImports(spec: AdapterSpec, lang: ProjectLang): string[] {
  const names = [
    "Action",
    "defineAgent",
    ...(spec.ask === undefined ? [] : ["evalLlmFrom"]),
    "resolvePort",
    "setGjallarLogLevel",
  ];
  const lines = [`import { ${names.join(", ")} } from ${lit(SDK_PACKAGE)};`];
  if (lang === "ts" && spec.usesContext) {
    lines.push(`import type { AgentContext } from ${lit(SDK_PACKAGE)};`);
  }
  return lines;
}

/** Render the complete adapter file for `framework`. */
export function renderAdapter(framework: FrameworkId, ctx: AdapterContext): string {
  const spec = ADAPTER_TEMPLATES[framework];
  const lang = ctx.lang;

  const sections: readonly (readonly string[])[] = [
    docComment([
      `Gjallar deployment adapter for ${spec.label}.`,
      "",
      ...spec.header,
      "",
      "Generated by `gjallar init`. Next steps:",
      spec.agentImport === null
        ? "  1. write the SYSTEM prompt below"
        : "  1. point the import below at your agent",
      "  2. describe each capability in your customer's words",
      `  3. run it, then \`gjallar verify <url>\` and \`gjallar publish\``,
    ]),
    [`// agent: ${slugify(ctx.name)}`],
    [
      'import { pathToFileURL } from "node:url";',
      "",
      ...renderSdkImports(spec, lang),
      ...spec.imports,
      ...(lang === "ts" ? (spec.typeImports ?? []) : []),
    ],
    ...(spec.agentImport === null ? [] : [[renderAgentImportBlock(framework, lang)]]),
    ...(spec.prelude === undefined ? [] : [spec.prelude(ctx.name, lang)]),
    [
      ...docComment([
        spec.agentImport === null
          ? "Answer one Gjallar message and return the reply."
          : "Forward one Gjallar message to your agent and return its reply.",
      ]),
      renderHandlerSignature(spec, lang),
      ...spec.body(lang),
      "}",
    ],
    ...(spec.ask === undefined
      ? []
      : [
          [
            ...docComment([
              "One plain model call for Gjallar's self-evaluation: no tools, its own timeout.",
            ]),
            renderAskSignature(lang),
            ...spec.ask(lang),
            "}",
          ],
        ]),
    renderActions(ctx.capabilities),
    [
      "export const agent = defineAgent({",
      `  name: ${lit(ctx.name)},`,
      `  description: ${lit(ctx.description)},`,
      `  industry: ${lit(ctx.industry)},`,
      "  // Set GJALLAR_PUBLIC_URL in the deployed environment. It is what",
      '  // flips signatureMode "auto" to strict, so production only accepts',
      "  // signed, non-replayed invocations from the Gjallar network. Left",
      "  // unset locally, the agent stays in warn mode so you can curl it.",
      '  publicUrl: process.env["GJALLAR_PUBLIC_URL"] ?? null,',
      "  actions,",
      "  brain: handler,",
      ...(spec.ask === undefined
        ? []
        : [
            "  // Without this, Gjallar's \"can you do this?\" question runs your agent's tools.",
            "  evalLlm: evalLlmFrom(ask, actions),",
          ]),
      "  // Lets your model say what it needs with no tool wired: the SDK adds one",
      "  // instruction to each message and reads a GJALLAR_NEED line from the reply,",
      "  // ending the turn asking Gjallar for that detail.",
      "  autoNeeds: true,",
      "});",
    ],
    [
      ...commentBlock([
        "Running this file starts the agent; importing it must not.",
      ]),
      "if (process.argv[1] !== undefined && import.meta.url === pathToFileURL(process.argv[1]).href) {",
      '  setGjallarLogLevel("info");',
      '  await agent.run("0.0.0.0", resolvePort(null));',
      "}",
    ],
  ];

  // Trailing whitespace can survive a multi-line cast; strip it so the
  // generated file is clean under any formatter/linter the operator runs.
  return `${sections.map((s) => s.join("\n")).join("\n\n").replace(/[ \t]+$/gm, "")}\n`;
}
