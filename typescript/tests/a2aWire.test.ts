/**
 * The A2A 1.0 wire contract, pinned on the TypeScript side.
 *
 * Mirror of `tests/test_a2a_wire.py` (Python SDK) and
 * `tests/agents/test_a2a_wire.py` (gjallar-api). All three ends asserting the
 * same rules separately is the only thing that keeps them from drifting apart
 * between releases — which is what happened before the 1.0 cut, when each end
 * kept its own idea of what a Part looked like and they agreed by accident.
 *
 * Each test names the 0.3 shape it refuses, because the failure mode being
 * defended against is not a typo. It is sliding back to the previous protocol
 * version while the docs still claim the new one.
 */

import { describe, expect, it } from "vitest";

import {
  A2A_VERSION,
  A2A_VERSION_HEADER,
  ERROR_INVALID_PARAMS,
  ERROR_METHOD_NOT_FOUND,
  ERROR_TASK_NOT_FOUND,
  LEGACY_METHOD_CANCEL_TASK,
  LEGACY_METHOD_GET_TASK,
  LEGACY_METHOD_NAMES,
  LEGACY_METHOD_SEND_MESSAGE,
  METHOD_CANCEL_TASK,
  METHOD_GET_TASK,
  METHOD_SEND_MESSAGE,
  ROLE_AGENT,
  ROLE_USER,
  TASK_STATE_COMPLETED,
  TASK_STATE_FAILED,
  TASK_STATE_INPUT_REQUIRED,
  buildFailedTask,
  buildInputRequiredTask,
  buildLegacyMessageSendBody,
  buildSendMessageBody,
  buildTaskResult,
  describeParts,
  firstText,
  isMethodNotFound,
  legacyTaskResult,
  partText,
  postSendMessage,
  resolveMethod,
  resultState,
  resultText,
  sendMessageResult,
  textPart,
  unwrapSendResult,
  versionHeaders,
  wrapSendResult,
} from "../src/a2aWire.js";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

describe("a Part is member-based", () => {
  it("emits no discriminator at all", () => {
    const part = textPart("hello");
    expect(part).toEqual({ text: "hello", mediaType: "text/plain" });
    expect("kind" in part).toBe(false); // 0.3 shape — 1.0 deleted it
    expect("type" in part).toBe(false); // pre-0.3 shape
    expect("mimeType" in part).toBe(false); // 0.3 spelling of mediaType
  });

  it("reads a 1.0 text part", () => {
    expect(partText({ text: "hi", mediaType: "text/plain" })).toBe("hi");
  });

  it("reads a bare text member, since mediaType is optional in 1.0", () => {
    expect(partText({ text: "hi" })).toBe("hi");
  });

  it("still reads a 0.3 part — we stopped emitting kind, not reading it", () => {
    expect(partText({ kind: "text", text: "hi" })).toBe("hi");
  });

  it.each([
    [{ url: "https://x/doc.pdf", filename: "doc.pdf" }],
    [{ raw: "YmFzZTY0", mediaType: "application/pdf" }],
    [{ data: { total: 42 } }],
  ])("does not read %o as text", (part) => {
    expect(partText(part)).toBeNull();
  });

  /**
   * A filename must never become the customer's request. This was a real bug
   * in this SDK: the reader asked only whether an object had a `text` key, so
   * an attachment's filename was answered as if the customer had typed it.
   * Member-based 1.0 reading ALONE would reopen it, because the part does
   * carry a `text` member.
   */
  it.each([
    [{ kind: "file", text: "receipt.pdf" }],
    [{ type: "file", text: "receipt.pdf" }],
    [{ kind: "data", text: '{"total": 42}' }],
  ])("refuses %o — a contradicting discriminator means malformed", (part) => {
    expect(partText(part)).toBeNull();
  });

  it("refuses a part carrying two content members (spec 4.1.6)", () => {
    expect(partText({ text: "caption", url: "https://x/doc.pdf" })).toBeNull();
  });

  it.each([["bare string"], [42], [null], [{}], [{ mediaType: "text/plain" }]])(
    "refuses %o as a Part",
    (part) => {
      expect(partText(part)).toBeNull();
    },
  );
});

describe("enums are ProtoJSON names (ADR-001)", () => {
  it("uses SCREAMING_SNAKE names, not 0.3's lowercase strings", () => {
    for (const name of [
      ROLE_USER,
      ROLE_AGENT,
      TASK_STATE_COMPLETED,
      TASK_STATE_FAILED,
      TASK_STATE_INPUT_REQUIRED,
    ]) {
      expect(name).toBe(name.toUpperCase());
    }
    expect(ROLE_USER).toBe("ROLE_USER");
    expect(TASK_STATE_COMPLETED).toBe("TASK_STATE_COMPLETED");
  });
});

describe("version negotiation", () => {
  /**
   * An ABSENT A2A-Version means 0.3 under the spec's own rule, so the header
   * is not decoration: without it a conformant peer reads our 1.0 payloads as
   * 0.3 and rejects them.
   */
  it("declares 1.0 on every message", () => {
    expect(versionHeaders()).toEqual({ "A2A-Version": "1.0" });
    expect(A2A_VERSION_HEADER).toBe("A2A-Version");
    expect(A2A_VERSION).toBe("1.0");
  });
});

/**
 * 1.0 renamed the JSON-RPC methods to PascalCase (spec 5.3, 9.1). This file
 * used to pin the opposite — "the method name survived 1.0" — on the strength
 * of a stale `"method": "category/action"` example left in spec 9.3. The
 * normative table and the proto say `SendMessage`, and the official a2a-sdk
 * answers `message/send` with -32601.
 */
describe("method names", () => {
  it("uses the 1.0 names", () => {
    expect(METHOD_SEND_MESSAGE).toBe("SendMessage");
    expect(METHOD_GET_TASK).toBe("GetTask");
    expect(METHOD_CANCEL_TASK).toBe("CancelTask");
  });

  it("maps every legacy name to its 1.0 name, and nothing else", () => {
    expect(LEGACY_METHOD_SEND_MESSAGE).toBe("message/send");
    expect(LEGACY_METHOD_GET_TASK).toBe("tasks/get");
    expect(LEGACY_METHOD_CANCEL_TASK).toBe("tasks/cancel");
    expect({ ...LEGACY_METHOD_NAMES }).toEqual({
      "message/send": "SendMessage",
      "tasks/get": "GetTask",
      "tasks/cancel": "CancelTask",
    });
    expect(Object.isFrozen(LEGACY_METHOD_NAMES)).toBe(true);
  });

  it.each([
    ["SendMessage", ["SendMessage", false]],
    ["GetTask", ["GetTask", false]],
    ["CancelTask", ["CancelTask", false]],
    ["message/send", ["SendMessage", true]],
    ["tasks/get", ["GetTask", true]],
    ["tasks/cancel", ["CancelTask", true]],
  ])("resolves %s to its method and dialect", (name, expected) => {
    expect(resolveMethod(name)).toEqual(expected);
  });

  // An inherited Object member must not resolve as a method name either.
  it.each([["sendMessage"], ["message/stream"], ["SendStreamingMessage"], [""], [null], [7], ["toString"], ["__proto__"]])(
    "resolves %o to nothing",
    (name) => {
      expect(resolveMethod(name)).toEqual([null, false]);
    },
  );

  it("names the JSON-RPC error codes it answers with", () => {
    expect(ERROR_TASK_NOT_FOUND).toBe(-32001);
    expect(ERROR_METHOD_NOT_FOUND).toBe(-32601);
    expect(ERROR_INVALID_PARAMS).toBe(-32602);
  });

  it("recognises method-not-found only as a JSON-RPC error", () => {
    expect(isMethodNotFound({ jsonrpc: "2.0", id: 1, error: { code: -32601, message: "x" } })).toBe(true);
    expect(isMethodNotFound({ jsonrpc: "2.0", id: 1, error: { code: -32001, message: "x" } })).toBe(false);
    expect(isMethodNotFound({ jsonrpc: "2.0", id: 1, result: {} })).toBe(false);
    expect(isMethodNotFound({ error: "-32601" })).toBe(false);
    expect(isMethodNotFound({ error: { code: "-32601" } })).toBe(false);
    expect(isMethodNotFound(null)).toBe(false);
    expect(isMethodNotFound([{ error: { code: -32601 } }])).toBe(false);
  });
});

describe("the 1.0 SendMessage envelope", () => {
  const body = (over: Record<string, unknown> = {}) =>
    buildSendMessageBody({
      message: "訂枱",
      messageId: "msg-1",
      contextId: "ctx-1",
      gjallarMeta: { locale: "zh-TW" },
      ...over,
    } as never);

  it("uses the 1.0 method name", () => {
    expect(body()["method"]).toBe("SendMessage");
  });

  /** The server issues task ids. An official a2a-sdk server answers a
   * client-chosen one with -32001 "Task not found" (observed). */
  it("names no task on a first send", () => {
    const msg = (body()["params"] as never)["message"] as Record<string, unknown>;
    expect("taskId" in msg).toBe(false);
    expect("taskId" in (body({ taskId: null })["params"] as never)["message"]).toBe(false);
  });

  it("names the agent's task on a continuation", () => {
    const msg = (body({ taskId: "agent-task-9" })["params"] as never)["message"];
    expect((msg as Record<string, unknown>)["taskId"]).toBe("agent-task-9");
  });

  /** `blocking` is 0.3; 1.0 spells it returnImmediately, and its default
   * (false) is the blocking call we want. */
  it("carries no 0.3 configuration member", () => {
    expect((body()["params"] as never)["configuration"]).toEqual({
      acceptedOutputModes: ["text/plain"],
      historyLength: 0,
    });
  });

  it("builds a 1.0-shaped Message", () => {
    expect((body()["params"] as never)["message"]).toEqual({
      messageId: "msg-1",
      role: "ROLE_USER",
      parts: [{ text: "訂枱", mediaType: "text/plain" }],
      contextId: "ctx-1",
    });
  });

  it("omits contextId rather than sending null", () => {
    expect("contextId" in ((body({ contextId: null })["params"] as never)["message"] as object)).toBe(false);
  });

  it("keeps Gjallar extensions vendor-namespaced, and omits empty ones", () => {
    expect((body()["params"] as never)["metadata"]).toEqual({ gjallar: { locale: "zh-TW" } });
    expect("metadata" in (body({ gjallarMeta: null })["params"] as object)).toBe(false);
    expect("metadata" in (body({ gjallarMeta: {} })["params"] as object)).toBe(false);
  });

  it("uses the JSON-RPC id it is given", () => {
    expect(body({ rpcId: "verify-msg" })["id"]).toBe("verify-msg");
    expect(body()["id"]).toBe(1);
  });
});

/**
 * The legacy dialect: sent only after an agent answers -32601 to
 * `SendMessage`, and byte-for-byte what every SDK before this change sent —
 * the deployed fleet depends on exactly this shape.
 */
describe("the legacy message/send envelope", () => {
  const body = (over: Record<string, unknown> = {}) =>
    buildLegacyMessageSendBody({
      message: "訂枱",
      taskId: "task-1",
      messageId: "msg-1",
      contextId: "ctx-1",
      gjallarMeta: { locale: "zh-TW" },
      ...over,
    } as never);

  it("keeps the 0.3 method name", () => {
    expect(body()["method"]).toBe("message/send");
  });

  it("keeps the 0.3 configuration", () => {
    expect((body()["params"] as never)["configuration"]).toEqual({
      acceptedOutputModes: ["text/plain"],
      blocking: true,
      historyLength: 0,
    });
  });

  /** Byte for byte, key order included: what the SDK sent before this change. */
  it("serialises exactly as it did before 1.0 names existed", () => {
    expect(JSON.stringify(body({ rpcId: "r-1" }))).toBe(
      '{"jsonrpc":"2.0","id":"r-1","method":"message/send","params":{"message":' +
        '{"messageId":"msg-1","role":"ROLE_USER","parts":[{"text":"訂枱","mediaType":"text/plain"}],' +
        '"taskId":"task-1","contextId":"ctx-1"},"configuration":{"acceptedOutputModes":["text/plain"],' +
        '"blocking":true,"historyLength":0},"metadata":{"gjallar":{"locale":"zh-TW"}}}}',
    );
  });

  it("builds a 1.0-shaped Message", () => {
    const msg = (body()["params"] as never)["message"] as Record<string, unknown>;
    expect(msg["role"]).toBe("ROLE_USER");
    expect(msg["parts"]).toEqual([{ text: "訂枱", mediaType: "text/plain" }]);
    expect("kind" in msg).toBe(false); // 1.0 Message (4.1.4) has no kind
  });

  it("puts identity on the message, not the params root", () => {
    const params = body()["params"] as Record<string, unknown>;
    expect(Object.keys(params).sort()).toEqual(["configuration", "message", "metadata"]);
    const msg = params["message"] as Record<string, unknown>;
    expect(msg["messageId"]).toBe("msg-1");
    expect(msg["taskId"]).toBe("task-1");
    expect(msg["contextId"]).toBe("ctx-1");
  });

  it("omits contextId rather than sending null", () => {
    const msg = (body({ contextId: null })["params"] as never)["message"];
    expect("contextId" in (msg as object)).toBe(false);
  });

  it("omits metadata when there is nothing to say", () => {
    expect("metadata" in (body({ gjallarMeta: {} })["params"] as object)).toBe(false);
    expect("metadata" in (body({ gjallarMeta: null })["params"] as object)).toBe(false);
  });

  /** So a non-Gjallar A2A network ignores our extensions instead of choking. */
  it("keeps Gjallar extensions vendor-namespaced", () => {
    expect((body()["params"] as never)["metadata"]).toEqual({
      gjallar: { locale: "zh-TW" },
    });
  });
});

describe("the task an agent answers with", () => {
  it("carries a member-based artifact part and a ProtoJSON state", () => {
    const r = buildTaskResult({ taskId: "t-1", text: "done" });
    expect((r["status"] as never)["state"]).toBe("TASK_STATE_COMPLETED");
    expect((r["artifacts"] as never)[0]["parts"]).toEqual([
      { text: "done", mediaType: "text/plain" },
    ]);
  });

  /**
   * The official client parses strictly: any member the proto does not
   * define is a ParseError, so a 1.0 Task holds proto members only.
   */
  it("holds only proto Task members, in proto order", () => {
    const r = buildTaskResult({ taskId: "t-1", text: "done", contextId: "c-1", metadata: { a: 1 } });
    expect(Object.keys(r)).toEqual(["id", "contextId", "status", "artifacts", "metadata"]);
    expect(r["id"]).toBe("t-1");
    expect(r["contextId"]).toBe("c-1");
  });

  /** `Artifact.artifact_id` is REQUIRED in the 1.0 proto; each is fresh. */
  it("gives every artifact its own id", () => {
    const first = (buildTaskResult({ taskId: "t", text: "a" })["artifacts"] as never)[0]["artifactId"];
    const second = (buildTaskResult({ taskId: "t", text: "a" })["artifacts"] as never)[0]["artifactId"];
    expect(first).toMatch(UUID);
    expect(second).toMatch(UUID);
    expect(first).not.toBe(second);
  });

  /** `Message.message_id` is REQUIRED in the 1.0 proto. */
  it("gives every status message an id", () => {
    const failed = buildFailedTask({ taskId: "t-1", message: "no" });
    expect((failed["status"] as never)["message"]["messageId"]).toMatch(UUID);
    const asking = buildInputRequiredTask({ taskId: "t-1", question: "Which day?", needs: [] });
    expect((asking["status"] as never)["message"]["messageId"]).toMatch(UUID);
    expect((asking["artifacts"] as never)[0]["artifactId"]).toMatch(UUID);
  });

  /**
   * `id` is what 1.0 calls it; `taskId` is what deployed callers read.
   * The legacy dialect keeps echoing it — dropping it would strand every
   * caller written against the old reply, and those callers never ask in
   * the 1.0 dialect, where the echo would be a ParseError.
   */
  it("carries both the spec id and the legacy taskId in the legacy dialect", () => {
    const r = legacyTaskResult(buildTaskResult({ taskId: "t-1", text: "done" }));
    expect(r["id"]).toBe("t-1");
    expect(r["taskId"]).toBe("t-1");
    expect(Object.keys(r)).toEqual(["id", "taskId", "status", "artifacts"]);
  });

  /** That answer never carried a contextId, and the legacy dialect is frozen. */
  it("drops the contextId in the legacy dialect, and keeps it in 1.0", () => {
    const task = buildInputRequiredTask({ taskId: "t-1", question: "Which day?", needs: [], contextId: "c-1" });
    const legacy = legacyTaskResult(task);
    expect(Object.keys(legacy)).toEqual(["id", "taskId", "status", "artifacts", "metadata"]);
    expect(sendMessageResult(task, true)).toEqual(legacy);
    expect(sendMessageResult(task, false)).toEqual({ task });
    expect((sendMessageResult(task, false)["task"] as never)["contextId"]).toBe("c-1");
  });

  it("leaves the task it echoes untouched", () => {
    const task = buildTaskResult({ taskId: "t-1", text: "done" });
    const before = JSON.stringify(task);
    legacyTaskResult(task);
    expect(JSON.stringify(task)).toBe(before);
  });

  /** A sweep, not a field check — drift reappears wherever it is easiest. */
  it("contains no 0.3 spelling anywhere, in either dialect", () => {
    const task = buildTaskResult({ taskId: "t-1", text: "done" });
    for (const blob of [JSON.stringify(wrapSendResult(task)), JSON.stringify(legacyTaskResult(task))]) {
      for (const legacy of ['"kind"', '"mimeType"', '"completed"']) {
        expect(blob).not.toContain(legacy);
      }
    }
  });

  it("puts a failure's explanation in status.message, not artifacts", () => {
    const r = buildFailedTask({ taskId: "t-1", message: "handler raised" });
    const status = r["status"] as Record<string, unknown>;
    expect(status["state"]).toBe("TASK_STATE_FAILED");
    const msg = status["message"] as Record<string, unknown>;
    expect(msg["role"]).toBe("ROLE_AGENT");
    expect(firstText(msg["parts"])).toBe("handler raised");
    expect("artifacts" in r).toBe(false); // a failure produced no output
  });

  /** The state a Message result cannot carry at all. */
  it("can say it is waiting on the caller", () => {
    const r = buildFailedTask({
      taskId: "t-1",
      message: "Friday or Saturday?",
      state: TASK_STATE_INPUT_REQUIRED,
    });
    expect((r["status"] as never)["state"]).toBe("TASK_STATE_INPUT_REQUIRED");
  });
});

/**
 * `SendMessageResponse` is a oneof: `{task: ...}` or `{message: ...}`. The
 * official client refuses a bare Task with a ParseError, and an official
 * agent's answer read unwrapped has no text.
 */
describe("the SendMessage result is a oneof", () => {
  const task = { id: "t", status: { state: "TASK_STATE_COMPLETED" } };

  it("wraps a task", () => {
    expect(wrapSendResult(task)).toEqual({ task });
  });

  it("unwraps a wrapped task", () => {
    expect(unwrapSendResult({ task })).toBe(task);
  });

  it("unwraps a wrapped message", () => {
    const message = { messageId: "m", role: "ROLE_AGENT", parts: [{ text: "hi" }] };
    expect(unwrapSendResult({ message })).toBe(message);
  });

  it.each<unknown>([
    { id: "t", status: { state: "TASK_STATE_COMPLETED" } },
    { messageId: "m", role: "ROLE_AGENT", parts: [{ text: "hi" }] },
    // A bare Task whose own members include one named "task" is still a Task.
    { id: "t", status: {}, task: { id: "other" } },
    { artifacts: [], task: { id: "other" } },
    { parts: [], message: { parts: [] } },
    { task: "not-an-object" },
    { message: ["not-an-object"] },
    null,
    "text",
    3,
    {},
  ])("returns %j unchanged", (result) => {
    expect(unwrapSendResult(result)).toBe(result);
  });

  it("lets the readers read a wrapped task", () => {
    const wrapped = {
      task: {
        id: "t",
        status: { state: "TASK_STATE_INPUT_REQUIRED" },
        artifacts: [{ artifactId: "a", parts: [{ text: "which day?" }] }],
      },
    };
    expect(resultText(wrapped)).toBe("which day?");
    expect(resultState(wrapped)).toBe("TASK_STATE_INPUT_REQUIRED");
  });

  it("lets the readers read a wrapped message", () => {
    const wrapped = { message: { messageId: "m", role: "ROLE_AGENT", parts: [{ text: "hi" }] } };
    expect(resultText(wrapped)).toBe("hi");
    expect(resultState(wrapped)).toBeNull();
  });
});

describe("reading a result back", () => {
  // All three answer shapes are legal in 1.0; refusing one turns a
  // spec-correct peer into a hard failure, a bug this project shipped once.
  it("reads artifacts", () => {
    expect(resultText({ artifacts: [{ parts: [{ text: "a" }] }] })).toBe("a");
  });

  it("reads a bare Message result", () => {
    expect(resultText({ parts: [{ text: "b" }] })).toBe("b");
  });

  it("reads a Task's status.message", () => {
    expect(resultText({ status: { message: { parts: [{ text: "c" }] } } })).toBe("c");
  });

  /** An agent may split one answer; returning only the first truncates it. */
  it("keeps every text part across every artifact", () => {
    expect(
      resultText({
        artifacts: [
          { parts: [{ text: "Line 1" }] },
          { parts: [{ text: "Line 2" }, { text: "Line 3" }] },
        ],
      }),
    ).toBe("Line 1\nLine 2\nLine 3");
  });

  it("finds no text in a file-only reply", () => {
    expect(resultText({ artifacts: [{ parts: [{ url: "s3://x" }] }] })).toBeNull();
  });

  it.each([[null], ["str"], [42], [{}], [{ artifacts: [] }]])(
    "returns null for the unreadable result %o",
    (result) => {
      expect(resultText(result)).toBeNull();
    },
  );

  it("reads the declared state", () => {
    expect(resultState({ status: { state: "TASK_STATE_FAILED" } })).toBe(
      "TASK_STATE_FAILED",
    );
  });

  it("reports no state for a Message result", () => {
    expect(resultState({ parts: [{ text: "x" }] })).toBeNull();
  });
});

/**
 * The log line an operator sees when a call is rejected as textless. Under 1.0
 * there is no discriminator to print, so naming the MEMBER each part carried
 * is the only way the message says anything useful about why the request was
 * unreadable.
 */
describe("describing parts for the rejection log", () => {
  it("names the member each part carried", () => {
    expect(describeParts([{ url: "s3://x" }, { data: {} }, { text: "hi" }])).toEqual([
      "url",
      "data",
      "text",
    ]);
  });

  it("shows a contradicting legacy discriminator", () => {
    expect(describeParts([{ kind: "file", text: "receipt.pdf" }])).toEqual([
      'text+kind="file"',
    ]);
  });

  it("says so when a part carries no content member at all", () => {
    expect(describeParts([{ mediaType: "text/plain" }])).toEqual(["no-content-member"]);
  });

  /**
   * This SDK accepts a bare string; the network's own /a2a does not. A caller
   * who works against an SDK agent and then posts the same `parts: ["hello"]`
   * to Gjallar's endpoint gets an empty-message error, so the diagnostic has to
   * name the shape rather than print "string".
   */
  it("names a bare string as such", () => {
    expect(describeParts(["hello"])).toEqual(["bare-string (not a Part)"]);
  });

  it("names other non-parts too", () => {
    expect(describeParts([42, null])).toEqual([
      "number (not a Part)",
      "object (not a Part)",
    ]);
  });
});

/**
 * Sending (design R2): `SendMessage` first, and the legacy body once more only
 * when the agent answered -32601 — the one answer that proves the method was
 * never dispatched, so the retry cannot run the work twice.
 */
describe("postSendMessage", () => {
  const reply = (status: number, body: unknown) => ({
    status,
    text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
  });
  const NOT_FOUND = { jsonrpc: "2.0", id: 1, error: { code: -32601, message: "Method not found" } };

  it("sends the 1.0 body, and stops at any answer but -32601", async () => {
    const sent: unknown[] = [];
    let legacyBuilt = 0;
    const outcome = await postSendMessage(
      async (url, body, timeoutMs, headers) => {
        sent.push([url, body, timeoutMs, headers]);
        return reply(200, { jsonrpc: "2.0", id: 1, result: {} });
      },
      "https://a.example.com/a2a",
      {
        body: { method: "SendMessage" },
        legacyBody: () => {
          legacyBuilt += 1;
          return { method: "message/send" };
        },
        timeoutMs: 5,
      },
    );
    expect(sent).toEqual([["https://a.example.com/a2a", { method: "SendMessage" }, 5, { "A2A-Version": "1.0" }]]);
    expect(legacyBuilt).toBe(0); // built only when sent, so its ids are fresh
    expect(outcome.legacy).toBe(false);
    expect(outcome.text).toBe('{"jsonrpc":"2.0","id":1,"result":{}}');
  });

  it("re-sends the legacy body once on -32601, and returns that answer", async () => {
    const methods: unknown[] = [];
    const outcome = await postSendMessage(
      async (_url, body) => {
        methods.push(body["method"]);
        return methods.length === 1 ? reply(200, NOT_FOUND) : reply(401, "refused");
      },
      "u",
      { body: { method: "SendMessage" }, legacyBody: () => ({ method: "message/send" }), timeoutMs: 5 },
    );
    expect(methods).toEqual(["SendMessage", "message/send"]);
    expect(outcome).toMatchObject({ legacy: true, text: "refused" });
    expect(outcome.reply.status).toBe(401);
  });

  it("does not retry a second time", async () => {
    let calls = 0;
    const outcome = await postSendMessage(
      async () => {
        calls += 1;
        return reply(200, NOT_FOUND);
      },
      "u",
      { body: {}, legacyBody: () => ({}), timeoutMs: 5 },
    );
    expect(calls).toBe(2);
    expect(outcome.legacy).toBe(true);
  });

  it("lets a transport error on the first attempt propagate, unretried", async () => {
    let calls = 0;
    await expect(
      postSendMessage(
        async () => {
          calls += 1;
          throw new TypeError("fetch failed");
        },
        "u",
        { body: {}, legacyBody: () => ({}), timeoutMs: 5 },
      ),
    ).rejects.toThrow("fetch failed");
    expect(calls).toBe(1);
  });
});
