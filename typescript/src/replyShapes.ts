/**
 * What a handler's reply looks like on the wire, in each of the shapes `/a2a`
 * answers in: the flat direct `{response}` body and the JSON-RPC send result,
 * in the dialect the caller's method name chose (see a2aWire.ts).
 *
 * Every shape follows one rule, and this is the one place it is written: a
 * `NeedInput` ends the invocation in `input-required`, carrying the question
 * where a plain client reads and the needs, structured, where Gjallar reads
 * (see needs.ts); a string completes the task. Python writes the rule out at
 * both call sites in `server.py`; the port keeps it here so the routes cannot
 * drift apart.
 */

import {
  TASK_STATE_INPUT_REQUIRED,
  buildInputRequiredTask,
  buildTaskResult,
  sendMessageResult,
} from "./a2aWire.js";
import { NeedInput } from "./needs.js";

/** Who the Task is, and which dialect to answer in. */
export interface TaskReplyIdentity {
  readonly taskId: string;
  readonly contextId: string;
  /** The caller used a legacy method name (`message/send`). */
  readonly legacy: boolean;
}

/** The flat `{"response": ...}` body the direct `{"message": ...}` form answers with. */
export function directReplyBody(reply: string | NeedInput, taskId: string): Record<string, unknown> {
  if (reply instanceof NeedInput) {
    return { response: reply.question, taskId, state: TASK_STATE_INPUT_REQUIRED, needs: reply.asWire() };
  }
  return { response: reply, taskId };
}

/**
 * The `result` a send is answered with.
 *
 * 1.0 dialect: the Task wrapped as `{task}`, carrying the contextId — the
 * caller's, or the one this server minted, which the spec says it MUST return.
 * Legacy dialect: exactly the answer it always got — the bare Task with the
 * `taskId` echo and no contextId.
 */
export function taskReplyResult(
  reply: string | NeedInput,
  identity: TaskReplyIdentity,
): Record<string, unknown> {
  const { taskId, contextId, legacy } = identity;
  const task =
    reply instanceof NeedInput
      ? buildInputRequiredTask({ taskId, question: reply.question, needs: reply.asWire(), contextId })
      : buildTaskResult({ taskId, text: reply, contextId });
  return sendMessageResult(task, legacy);
}
