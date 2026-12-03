/**
 * One memory tool, every LLM provider's envelope.
 *
 * Twin of src/gjallar/tool_formats.py — keep the registry, the description,
 * and the five envelope shapes in step with it; the tests pin the invariants.
 * TOOL_NAME, TOOL_DESCRIPTION and PARAMETERS_SCHEMA are pinned byte-for-byte
 * against that module in BOTH suites, so editing one of the three here means
 * editing it there in the same commit.
 * See that module's docstring for the full design rationale. The short
 * version: providers collapse into five envelope families (openai /
 * openai-responses / anthropic / gemini / bedrock), the tool content is
 * defined exactly once, and the registry maps whatever name the developer
 * has — provider or model — onto the right wrapper.
 *
 *     import { recallTool } from "gjallar-sdk";
 *     const tools = [recallTool("deepseek")];       // provider name
 *     const tools = [recallTool("claude-opus-5")]; // model name works too
 */

import { formatRecall, recall, recallAvailable } from "./history.js";
import {
  FETCH_TOOL_DESCRIPTION,
  FETCH_TOOL_NAME,
  FETCH_TOOL_PARAMETERS_SCHEMA,
} from "./historyTool.js";
import {
  NEED_INPUT_PARAMETERS_SCHEMA,
  NEED_INPUT_TOOL_DESCRIPTION,
  NEED_INPUT_TOOL_NAME,
} from "./needs.js";

export const TOOL_NAME = "recall_past_conversations";

export const TOOL_DESCRIPTION =
  "Look up what THIS same customer said in EARLIER conversations with us. " +
  "Use it when the customer refers to a previous visit or order, says " +
  "'the usual' or 'same as last time', asks what they told us before, or " +
  "when knowing their stated preferences would change your answer. " +
  "Do NOT use it for anything said earlier in the CURRENT conversation — " +
  "that is already visible to you. " +
  "Results may be empty: the customer may be new or may not have consented " +
  "to cross-conversation memory; answer normally in that case.";

const QUERY_DESCRIPTION =
  "What you want to know, as a short natural-language phrase — e.g. " +
  "'seating preference', 'food allergies', 'what they ordered last time'. " +
  "Phrase the INFORMATION NEED, not the customer's literal words.";

/** Canonical JSON Schema; every envelope embeds THIS object. */
export const PARAMETERS_SCHEMA = {
  type: "object",
  properties: { query: { type: "string", description: QUERY_DESCRIPTION } },
  required: ["query"],
} as const;

export type EnvelopeFamily =
  | "openai"
  | "openai-responses"
  | "anthropic"
  | "gemini"
  | "bedrock";

/** One tool as every envelope sees it: a name, what it is for, its schema. */
interface Tool {
  name: string;
  description: string;
  schema: Record<string, unknown>;
}

const RECALL: Tool = { name: TOOL_NAME, description: TOOL_DESCRIPTION, schema: PARAMETERS_SCHEMA };
const NEED_INPUT: Tool = {
  name: NEED_INPUT_TOOL_NAME,
  description: NEED_INPUT_TOOL_DESCRIPTION,
  schema: NEED_INPUT_PARAMETERS_SCHEMA,
};
const FETCH: Tool = {
  name: FETCH_TOOL_NAME,
  description: FETCH_TOOL_DESCRIPTION,
  schema: FETCH_TOOL_PARAMETERS_SCHEMA,
};

const FAMILIES: Record<EnvelopeFamily, (tool: Tool) => Record<string, unknown>> = {
  openai: (tool) => ({
    type: "function",
    function: { name: tool.name, description: tool.description, parameters: tool.schema },
  }),
  // OpenAI's Responses API flattens the definition; the nested Chat
  // Completions shape 400s there ("Missing required parameter: 'tools[0].name'").
  "openai-responses": (tool) => ({
    type: "function",
    name: tool.name,
    description: tool.description,
    parameters: tool.schema,
  }),
  anthropic: (tool) => ({
    name: tool.name,
    description: tool.description,
    input_schema: tool.schema,
  }),
  // camelCase: the JS @google/genai SDK's request converter copies only
  // whitelisted camelCase keys — a snake_case "function_declarations" is
  // silently dropped and the tool never reaches the model. (The PYTHON
  // google-genai SDK is the one that takes snake_case; its twin module
  // emits that. Raw REST also uses camelCase.)
  gemini: (tool) => ({
    functionDeclarations: [{
      name: tool.name,
      description: tool.description,
      // Google's restricted Schema cannot express the need's strict JSON
      // Schema constraints. Preserve them on its JSON Schema surface.
      ...(tool.name === NEED_INPUT_TOOL_NAME
        ? { parametersJsonSchema: tool.schema }
        : { parameters: tool.schema }),
    }],
  }),
  bedrock: (tool) => ({
    toolSpec: {
      name: tool.name,
      description: tool.description,
      inputSchema: { json: tool.schema },
    },
  }),
};

/**
 * The `ask_for_detail` tool (see needs.ts) in the envelope `target`'s API
 * expects — the schema half; `needInputTool()` is the execution half, and
 * `needInputFromToolCall` turns a raw tool call into the NeedInput to return.
 */
export function needInputToolSpec(target: string = "openai"): Record<string, unknown> {
  return FAMILIES[resolveFormat(target)](NEED_INPUT);
}

/**
 * Provider/alias → envelope family. A wrong mapping WITHIN the openai family
 * is harmless (identical envelope); only three boundaries have to be right.
 */
export const PROVIDER_FORMATS: Record<string, EnvelopeFamily> = {
  openai: "openai",
  "openai-responses": "openai-responses",
  responses: "openai-responses",
  deepseek: "openai", qwen: "openai", dashscope: "openai",
  groq: "openai", kimi: "openai", moonshot: "openai", minimax: "openai",
  meta: "openai", llama: "openai", mistral: "openai", xai: "openai",
  grok: "openai", zhipu: "openai", glm: "openai", yi: "openai",
  stepfun: "openai", doubao: "openai", hunyuan: "openai", baichuan: "openai",
  cohere: "openai", together: "openai", fireworks: "openai",
  openrouter: "openai",
  // Chat-compatible but NO tools parameter as of 2026-08 — right envelope
  // if Perplexity ships tool calling; sonar will not call it today.
  perplexity: "openai",
  ollama: "openai",
  vllm: "openai", nvidia: "openai", azure: "openai", "azure-openai": "openai",
  anthropic: "anthropic", claude: "anthropic",
  google: "gemini", gemini: "gemini",
  bedrock: "bedrock", aws: "bedrock",
};

// Bedrock model IDs embed the ORIGINAL vendor's name ("anthropic.claude-…"),
// so this pattern must win over vendor-prefix sniffing below.
// Geo prefix includes hyphenated GovCloud ("us-gov."). Vendor roster as
// shipped on Bedrock — exact provider-name lookups win before this runs,
// and vendors' own model names (qwen-max) have no dot after the word.
const BEDROCK_MODEL_ID =
  /^(?:[a-z]{2,6}(?:-[a-z]{2,6})?\.)?(?:anthropic|amazon|meta|mistral|cohere|ai21|deepseek|qwen|openai|minimax|moonshotai|xai|zai|writer|google|nvidia)\./;

const MODEL_PREFIXES: Array<[string, EnvelopeFamily]> = [
  ["claude", "anthropic"], ["gemini", "gemini"],
  ["gpt-", "openai"], ["o1", "openai"], ["o3", "openai"], ["o4", "openai"],
  ["deepseek", "openai"], ["qwen", "openai"], ["qwq", "openai"],
  ["moonshot", "openai"], ["kimi", "openai"],
  ["abab", "openai"], ["minimax", "openai"],
  ["llama", "openai"], ["mistral", "openai"], ["mixtral", "openai"],
  ["grok", "openai"], ["glm", "openai"], ["yi-", "openai"], ["step-", "openai"],
  ["doubao", "openai"], ["hunyuan", "openai"],
  ["command", "openai"], ["sonar", "openai"],
];

/**
 * Every provider the registry knows, as an importable namespace — the
 * ergonomic face of PROVIDER_FORMATS. IDE autocomplete lists every provider,
 * and a typo is a compile-time error instead of a runtime throw:
 *
 *     import { model, recallTool } from "gjallar-sdk";
 *     const tools = [recallTool(model.deepseek)];
 *
 * Values ARE the registry keys; a test pins the two sets equal, and the twin
 * test also pins this object against the Python Model enum so the languages
 * cannot drift.
 */
export const model = {
  openai: "openai",
  openaiResponses: "openai-responses",
  responses: "responses",
  deepseek: "deepseek",
  qwen: "qwen",
  dashscope: "dashscope",
  groq: "groq",
  kimi: "kimi",
  moonshot: "moonshot",
  minimax: "minimax",
  meta: "meta",
  llama: "llama",
  mistral: "mistral",
  xai: "xai",
  grok: "grok",
  zhipu: "zhipu",
  glm: "glm",
  yi: "yi",
  stepfun: "stepfun",
  doubao: "doubao",
  hunyuan: "hunyuan",
  baichuan: "baichuan",
  cohere: "cohere",
  together: "together",
  fireworks: "fireworks",
  openrouter: "openrouter",
  perplexity: "perplexity",
  ollama: "ollama",
  vllm: "vllm",
  nvidia: "nvidia",
  azure: "azure",
  azureOpenai: "azure-openai",
  anthropic: "anthropic",
  claude: "claude",
  google: "google",
  gemini: "gemini",
  bedrock: "bedrock",
  aws: "aws",
} as const;

export type ModelName = (typeof model)[keyof typeof model];

/** Map a provider name, alias, or model name to an envelope family. */
export function resolveFormat(target: string): EnvelopeFamily {
  const t = (target ?? "").trim().toLowerCase();
  if (!t) return "openai";
  // Object.hasOwn, not `in`: `in` walks the prototype chain, so a target
  // of "toString" would "resolve" to undefined and crash downstream.
  if (Object.hasOwn(FAMILIES, t)) return t as EnvelopeFamily;
  if (Object.hasOwn(PROVIDER_FORMATS, t)) return PROVIDER_FORMATS[t]!;
  if (BEDROCK_MODEL_ID.test(t)) return "bedrock";
  for (const [prefix, family] of MODEL_PREFIXES) {
    if (t.startsWith(prefix)) return family;
  }
  throw new Error(
    `Unknown provider or model ${JSON.stringify(target)}. Known providers: ` +
    `${Object.keys(PROVIDER_FORMATS).sort().join(", ")}. ` +
    "If your provider exposes an OpenAI-compatible API (most do), use recallTool('openai').",
  );
}

/**
 * The current-conversation history tool (see historyTool.ts) in the envelope
 * `target`'s API expects — the object you put in that API's `tools` list.
 * `target` is a provider name, an envelope family or a model name, as for
 * {@link recallTool}.
 *
 * Schema half only: it reads nothing. When the model calls the tool, run the
 * call with `runFetchTool(args)` and hand the result back as the tool result,
 * or give a framework that takes a function `fetchToolFunction()`.
 */
export function fetchTool(target: string = "openai"): Record<string, unknown> {
  return FAMILIES[resolveFormat(target)](FETCH);
}

/**
 * The recall tool in the envelope `target`'s API expects — the object you put
 * in that API's `tools` list. Schema half only; execute with
 * {@link recallToolFunction} or `recall()` + `formatRecall()` when the model
 * calls it.
 */
export function recallTool(target: string = "openai"): Record<string, unknown> {
  return FAMILIES[resolveFormat(target)](RECALL);
}

/**
 * The recall tool as a plain async function — schema AND execution — for
 * frameworks that ingest functions directly (LangChain, tool runners) and as
 * the executor for the dict path. Never throws in normal operation: outside a
 * handler or without consent it returns a sentence the model can act on.
 */
export function recallToolFunction(): (query: string) => Promise<string> {
  return async function recall_past_conversations(query: string): Promise<string> {
    if (!recallAvailable()) {
      return (
        "Cross-conversation memory is not available here " +
        "(new customer, no consent, or not inside an invocation)."
      );
    }
    try {
      const block = formatRecall(await recall(query));
      return block || "No relevant past conversations found.";
    } catch {
      return "Memory lookup failed; answer from the current conversation.";
    }
  };
}
