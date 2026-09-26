/**
 * What a handler's reply looks like on the wire, in each of the two shapes
 * `/a2a` answers in: the flat direct `{response}` body and the JSON-RPC
 * `message/send` Task result.
 *
 * Both shapes follow one rule, and this is the one place it is written: a
 * `NeedInput` ends the invocation in `input-required`, carrying the question
 * where a plain client reads and the needs, structured, where Gjallar reads
 * (see needs.ts); a string completes the task. Python writes the rule out at
 * both call sites in `server.py`; the port keeps it here so the two routes
 * cannot drift apart.
 */

import { TASK_STATE_INPUT_REQUIRED, buildInputRequiredTask, buildTaskResult } from "./a2aWire.js";
import { NeedInput } from "./needs.js";

/** The flat `{"response": ...}` body the direct `{"message": ...}` form answers with. */
export function directReplyBody(reply: string | NeedInput, taskId: string): Record<string, unknown> {
  if (reply instanceof NeedInput) {
    return { response: reply.question, taskId, state: TASK_STATE_INPUT_REQUIRED, needs: reply.asWire() };
  }
  return { response: reply, taskId };
}

/** The Task a `message/send` result carries. */
export function taskReplyResult(reply: string | NeedInput, taskId: string): Record<string, unknown> {
  if (reply instanceof NeedInput) {
    return buildInputRequiredTask({ taskId, question: reply.question, needs: reply.asWire() });
  }
  return buildTaskResult({ taskId, text: reply });
}
