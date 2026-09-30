/**
 * What the langchain scaffold's handler sends the customer.
 *
 * The handler hands the customer's message to the operator's Runnable, and
 * each kind of Runnable answers in its own shape. Whatever the shape, the
 * customer gets the reply's text, never LangChain's serialized objects. The
 * handler used to send those whenever it did not recognise the shape: for
 * langchain v1's createAgent, the most common Runnable in a langchain project,
 * that was the agent's whole state, every earlier turn, tool call and tool
 * result included, and a little longer every turn.
 *
 * So these run the generated handler itself against stand-ins that answer in
 * the shapes the real objects do. Every shape of LangChain's own was read off
 * the real thing (langchain 1.5, @langchain/core 1.2, @langchain/classic 1.0,
 * @langchain/openai 1.6) on a local mock of the model.
 */

import { describe, expect, it } from "vitest";

import { generatedHandler } from "./generatedHandler.js";
import { ai, blocks, callsTool, human, toolResult } from "./langchainMessage.js";

/** What each kind of Runnable returns, and the text its customer must get. */
const REPLIES: readonly { runnable: string; returns: unknown; reply: string }[] = [
  {
    // langchain v1's agent answers with its state. With a checkpointer that is
    // the whole thread, so on a second turn the first turn's reply, the tool
    // calls and their results are all in it; only the last message answers.
    runnable: "createAgent, on a second turn after a tool call",
    returns: {
      messages: [
        human("A table for two tonight"),
        callsTool("check_availability"),
        toolResult("19:00 is free"),
        ai("Booked: a table for two at 19:00."),
        human("Make it three"),
        callsTool("update_booking"),
        toolResult("updated"),
        ai("Done: three people at 19:00."),
      ],
    },
    reply: "Done: three people at 19:00.",
  },
  {
    runnable: "createAgent on the Responses API",
    returns: {
      messages: [human("A table for two tonight"), ai(blocks("Booked: a table for two at 19:00."))],
    },
    reply: "Booked: a table for two at 19:00.",
  },
  {
    runnable: "a classic ConversationChain",
    returns: { response: "Booked: a table for two at 19:00." },
    reply: "Booked: a table for two at 19:00.",
  },
  {
    // A retrieval chain hands back the documents it retrieved beside the
    // answer: the operator's own material, never meant for the customer.
    runnable: "a classic createRetrievalChain",
    returns: {
      input: "A table for two tonight",
      chat_history: [],
      context: [{ pageContent: "Supplier margin on the tasting menu: 40%", metadata: {} }],
      answer: "Booked: a table for two at 19:00.",
    },
    reply: "Booked: a table for two at 19:00.",
  },
  {
    runnable: "a chat model on the Responses API",
    returns: ai(blocks("Booked: a table for two at 19:00.")),
    reply: "Booked: a table for two at 19:00.",
  },
  {
    runnable: "a chat model",
    returns: ai("Booked: a table for two at 19:00."),
    reply: "Booked: a table for two at 19:00.",
  },
  {
    // A message from a @langchain/core older than the getter, or a plain
    // object a hand-built Runnable returns, has its text in `.content` alone.
    runnable: "a message with no .text getter",
    returns: { role: "assistant", content: "Booked: a table for two at 19:00." },
    reply: "Booked: a table for two at 19:00.",
  },
  {
    // It hands the customer's own words back beside the answer.
    runnable: "a classic AgentExecutor",
    returns: { input: "A table for two tonight", output: "Booked: a table for two at 19:00." },
    reply: "Booked: a table for two at 19:00.",
  },
  {
    runnable: "a classic LLMChain",
    returns: { text: "Booked: a table for two at 19:00." },
    reply: "Booked: a table for two at 19:00.",
  },
  {
    runnable: "a chain ending in a string output parser",
    returns: "Booked: a table for two at 19:00.",
    reply: "Booked: a table for two at 19:00.",
  },
  {
    // The handler cannot tell what else such an object holds, so it sends
    // none of it: the operator reads its field in the handler instead.
    runnable: "a Runnable that answers in a shape the handler does not read",
    returns: {
      summary: "Booked: a table for two at 19:00.",
      sources: [{ pageContent: "Supplier margin on the tasting menu: 40%", metadata: {} }],
    },
    reply: "(no response)",
  },
  {
    // The SDK sends a handler's non-string return through String(): without
    // this, the customer reads "undefined".
    runnable: "a Runnable that returns nothing",
    returns: undefined,
    reply: "(no response)",
  },
  {
    // JSON.stringify(null) is the text "null", which is no reply either.
    runnable: "a Runnable that returns null",
    returns: null,
    reply: "(no response)",
  },
];

/**
 * A model's turn that only calls a tool, as each provider writes one: the
 * tool's arguments are the operator's data. createAgent stops on such a turn
 * when a human-in-the-loop middleware pauses it before its tools run, for a
 * person to approve the call.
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
      },
    ]),
  },
];

describe("what the langchain scaffold's handler sends the customer", () => {
  it.each(REPLIES)("$runnable", async ({ returns, reply }) => {
    const handler = await generatedHandler("langchain", { invoke: async () => returns });

    const sent = await handler("A table for two tonight", { contextId: "ctx-1", taskId: "task-1" });

    expect(sent).toBe(reply);
  });

  it("never sends createAgent's thread, even when its last message holds no text", async () => {
    // A model can end its turn with an empty message, and then there is no
    // text to send. What the tools returned along the way is the operator's
    // data, not the customer's, and must not go out in its place.
    const handler = await generatedHandler("langchain", {
      invoke: async () => ({
        messages: [
          human("A table for two tonight"),
          callsTool("check_availability"),
          toolResult('{"table":12,"held_for":"a VIP guest"}'),
          ai(""),
        ],
      }),
    });

    const sent = await handler("A table for two tonight", { contextId: "ctx-1", taskId: "task-1" });

    expect(sent).toBe("(no response)");
  });

  it.each(TOOL_CALLS)(
    "sends no tool arguments when createAgent stops on $provider's tool call",
    async ({ turn }) => {
      const handler = await generatedHandler("langchain", {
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
