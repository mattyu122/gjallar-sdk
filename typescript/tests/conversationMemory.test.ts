/**
 * Whose memory a scaffold's handler reads and writes.
 *
 * One agent process serves every customer, and the Gjallar network sends each
 * conversation's turns with that conversation's `contextId`. LangChain keeps
 * memory outside the chain, keyed by the call's config, so the handler has to
 * hand that id over: without it RunnableWithMessageHistory refuses every call,
 * and an agent with a checkpointer (langchain's createAgent) throws — from a
 * background checkpoint write too, which ends a plain Node process.
 *
 * So these run the generated handler itself, cut from the file `gjallar init`
 * writes, against stand-ins that keep memory the way LangChain does and refuse
 * a call without their key as the real ones do. Two customers talk at once, so
 * a shared memory shows up as one hearing the other; each talks twice, so a
 * memory keyed per call instead of per conversation shows up as forgetting.
 */

import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { afterEach, describe, expect, it } from "vitest";

import { renderAdapter } from "../src/adapters.js";
import type { AgentContext, Handler } from "../src/index.js";

interface RunnableConfig {
  configurable?: Record<string, unknown>;
}

/**
 * The two ways LangChain JS keys memory on a call's config, each with what
 * the real thing returns and how it refuses a call that lacks its key.
 */
const KEYED_MEMORIES = [
  {
    // RunnableWithMessageHistory (@langchain/core 1.2): looks the history up
    // by `sessionId` and returns what the chain it wraps returns — an
    // AIMessage for prompt → model.
    name: "RunnableWithMessageHistory",
    key: "sessionId",
    reply: (heard: string): unknown => ({ content: heard }),
  },
  {
    // A checkpointer (MemorySaver, @langchain/langgraph 1.4), as in
    // langchain's createAgent: one thread per `thread_id`; the agent returns
    // its state.
    name: "a checkpointer",
    key: "thread_id",
    reply: (heard: string): unknown => ({ messages: [{ role: "assistant", content: heard }] }),
  },
] as const;

/** An operator's Runnable whose memory lives outside it, keyed on `key`. */
function keyedMemoryRunnable(key: string, reply: (heard: string) => unknown) {
  const memory = new Map<string, readonly string[]>();
  return {
    async invoke(input: unknown, config?: RunnableConfig): Promise<unknown> {
      const id = config?.configurable?.[key];
      if (typeof id !== "string" || id === "") throw new Error(`${key} is required`);
      const heard = [...(memory.get(id) ?? []), String(input)];
      memory.set(id, heard);
      return reply(heard.join(" | "));
    },
  };
}

const RENDER = {
  name: "Bella Italia",
  description: "Books tables.",
  industry: "restaurant",
  capabilities: [],
  lang: "js" as const,
};

let dir: string | undefined;

afterEach(() => {
  if (dir !== undefined) rmSync(dir, { recursive: true, force: true });
  dir = undefined;
});

/**
 * The handler `renderAdapter` writes, from its signature to its closing
 * brace, bound to `myAgent` — the name the template imports the operator's
 * agent as.
 */
async function generatedHandler(myAgent: unknown): Promise<Handler> {
  const source = renderAdapter("langchain", RENDER);
  const start = source.search(/^async function handler\(/m);
  expect(start, "no top-level async function handler(").toBeGreaterThanOrEqual(0);
  const handler = source.slice(start, source.indexOf("\n}\n", start) + 2);
  dir = mkdtempSync(join(tmpdir(), "gjallar-memory-"));
  const file = join(dir, "handler.mjs");
  writeFileSync(file, `export default (myAgent) => {\n${handler}\nreturn handler;\n};\n`);
  const module = (await import(pathToFileURL(file).href)) as { default: (a: unknown) => Handler };
  return module.default(myAgent);
}

/** The network's context for one turn: the conversation's id, a fresh task id. */
const turn = (contextId: string, taskId: string): AgentContext => ({ contextId, taskId });

describe("the langchain scaffold's memory", () => {
  it.each(KEYED_MEMORIES)(
    "$name: each conversation hears only itself, and remembers its last turn",
    async ({ key, reply }) => {
      const handler = await generatedHandler(keyedMemoryRunnable(key, reply));

      const [alice1, bob1] = (await Promise.all([
        handler("alice: a table for two", turn("ctx-alice", "task-1")),
        handler("bob: cancel my booking", turn("ctx-bob", "task-2")),
      ])) as string[];
      expect(alice1).toContain("alice: a table for two");
      expect(alice1).not.toContain("bob:");
      expect(bob1).toContain("bob: cancel my booking");
      expect(bob1).not.toContain("alice:");

      const [alice2, bob2] = (await Promise.all([
        handler("alice: make it three", turn("ctx-alice", "task-3")),
        handler("bob: and the deposit?", turn("ctx-bob", "task-4")),
      ])) as string[];
      expect(alice2).toContain("alice: a table for two | alice: make it three");
      expect(alice2).not.toContain("bob:");
      expect(bob2).toContain("bob: cancel my booking | bob: and the deposit?");
      expect(bob2).not.toContain("alice:");
    },
  );
});
