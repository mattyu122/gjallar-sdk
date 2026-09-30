/**
 * What the langgraph scaffold's handler sends the customer.
 *
 * A graph answers with its state, and the reply is the last message of its
 * thread. The handler read that message's `.content`, which is a string only
 * sometimes: @langchain/openai answers in a list of content blocks whenever it
 * uses the Responses API, which it picks by itself for gpt-5.6 and codex
 * models, among others, and Anthropic's replies with thinking are lists too.
 * The customer received the list as JSON. The reply is the message's text.
 *
 * So these run the generated handler itself against stand-ins that answer in
 * the shapes a real graph's state does (@langchain/langgraph 1.4,
 * @langchain/core 1.2, @langchain/openai 1.6, on a local mock of the model).
 */

import { describe, expect, it } from "vitest";

import { generatedHandler } from "./generatedHandler.js";
import { ai, blocks, callsTool, human, toolResult } from "./langchainMessage.js";
import type { ContentBlock } from "./langchainMessage.js";

const REPLY = "Booked: a table for two at 19:00.";

/** What the graph's state holds after the turn, and the text its customer must get. */
const REPLIES: readonly { graph: string; state: unknown; reply: string }[] = [
  {
    graph: "a model on OpenAI's Responses API",
    state: { messages: [human("A table for two tonight"), ai(blocks(REPLY))] },
    reply: REPLY,
  },
  {
    // The thinking is the model's own working, not the reply.
    graph: "an Anthropic model that thinks first",
    state: {
      messages: [
        human("A table for two tonight"),
        ai([
          { type: "thinking", thinking: "Two guests, tonight: 19:00 is free.", signature: "sig" },
          { type: "text", text: REPLY },
        ]),
      ],
    },
    reply: REPLY,
  },
  {
    // Anthropic splits an answer into a text block per citation: every one is
    // the reply, not only the first.
    graph: "an Anthropic model that cites its sources",
    state: {
      messages: [
        human("A table for two tonight"),
        ai([
          { type: "text", text: "Booked: a table for two at 19:00. " },
          { type: "text", text: "We open at 18:00.", citations: [] },
        ]),
      ],
    },
    reply: "Booked: a table for two at 19:00. We open at 18:00.",
  },
  {
    // A checkpointer keeps the whole thread, tool calls and their results
    // included; only the last message answers.
    graph: "a model on chat completions, after a tool call",
    state: {
      messages: [
        human("A table for two tonight"),
        callsTool("check_availability"),
        toolResult("19:00 is free"),
        ai(REPLY),
      ],
    },
    reply: REPLY,
  },
  {
    // A graph whose state has no message reducer keeps the plain objects its
    // nodes return, with their text in `.content` alone.
    graph: "a graph that keeps plain message objects",
    state: {
      messages: [
        { role: "user", content: "A table for two tonight" },
        { role: "assistant", content: REPLY },
      ],
    },
    reply: REPLY,
  },
  {
    graph: "a graph whose thread is empty",
    state: { messages: [] },
    reply: "(no response)",
  },
];

/**
 * A model's turn that only calls a tool, as each provider writes one: the
 * tool's arguments are the operator's data. A graph stops on such a turn when
 * it is paused before its tools run, `interruptBefore: ["tools"]`, for a person
 * to approve the call.
 */
const TOOL_CALLS: readonly { provider: string; turn: unknown }[] = [
  { provider: "OpenAI", turn: callsTool("hold_table", { table: 12, held_for: "a VIP guest" }) },
  {
    provider: "Anthropic",
    turn: ai([
      {
        type: "tool_use",
        id: "toolu_1",
        name: "hold_table",
        input: { table: 12, held_for: "a VIP guest" },
      } satisfies ContentBlock,
    ]),
  },
];

describe("what the langgraph scaffold's handler sends the customer", () => {
  it.each(REPLIES)("$graph", async ({ state, reply }) => {
    const handler = await generatedHandler("langgraph", { invoke: async () => state });

    const sent = await handler("A table for two tonight", { contextId: "ctx-1", taskId: "task-1" });

    expect(sent).toBe(reply);
  });

  it.each(TOOL_CALLS)(
    "sends no tool arguments when the graph stops on $provider's tool call",
    async ({ turn }) => {
      const handler = await generatedHandler("langgraph", {
        invoke: async () => ({ messages: [human("A table for two tonight"), turn] }),
      });

      const sent = await handler("A table for two tonight", {
        contextId: "ctx-1",
        taskId: "task-1",
      });

      expect(sent).toBe("(no response)");
    },
  );
});
