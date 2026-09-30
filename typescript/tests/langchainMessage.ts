/**
 * Stand-ins for LangChain's messages, for the tests that run a LangChain or
 * LangGraph scaffold's generated handler without the packages installed.
 * Every shape was read off the real thing (@langchain/core 1.2,
 * @langchain/openai 1.6) on a local mock of the model.
 */

/**
 * One block of a message's content, when the content is a list of blocks:
 * `text`, and whatever else a provider sends beside it (Anthropic's `thinking`
 * and `tool_use`, for instance).
 */
export interface ContentBlock {
  type: string;
  text?: string;
  [field: string]: unknown;
}

interface ToolCall {
  name: string;
  args: Record<string, unknown>;
  id: string;
  type: "tool_call";
}

/**
 * A message, as @langchain/core 1.2 builds one: `type` is its role and
 * `content` a string or a list of content blocks. `text` is a getter on the
 * class, not a field, that joins the text blocks. @langchain/openai sends a
 * list whenever it uses the Responses API, which it picks by itself for
 * gpt-5.6 and codex models, among others.
 */
export class Message {
  constructor(
    readonly type: "human" | "ai" | "tool",
    readonly content: string | readonly ContentBlock[],
    readonly tool_calls?: readonly ToolCall[],
  ) {}

  get text(): string {
    if (typeof this.content === "string") return this.content;
    return this.content
      .filter((block) => block.type === "text")
      .map((block) => block.text ?? "")
      .join("");
  }
}

export const human = (text: string): Message => new Message("human", text);
export const ai = (content: string | readonly ContentBlock[]): Message =>
  new Message("ai", content, []);
/** A model's turn that only calls a tool: no text, the tool's arguments in `tool_calls`. */
export const callsTool = (name: string, args: Record<string, unknown> = {}): Message =>
  new Message("ai", "", [{ name, args, id: `call_${name}`, type: "tool_call" }]);
export const toolResult = (text: string): Message => new Message("tool", text);
/** A Responses API reply's content: one text block. */
export const blocks = (text: string): ContentBlock[] => [{ type: "text", text, annotations: [] }];
