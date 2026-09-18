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
  ROLE_AGENT,
  ROLE_USER,
  TASK_STATE_COMPLETED,
  TASK_STATE_FAILED,
  TASK_STATE_INPUT_REQUIRED,
  buildFailedTask,
  buildMessageSendBody,
  buildTaskResult,
  describeParts,
  firstText,
  partText,
  resultState,
  resultText,
  textPart,
  versionHeaders,
} from "../src/a2aWire.js";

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

describe("the outbound message/send envelope", () => {
  const body = (over: Record<string, unknown> = {}) =>
    buildMessageSendBody({
      message: "訂枱",
      taskId: "task-1",
      messageId: "msg-1",
      contextId: "ctx-1",
      gjallarMeta: { locale: "zh-TW" },
      ...over,
    } as never);

  /**
   * Only the DATA MODEL changed in 1.0; the JSON-RPC binding kept
   * `{category}/{action}`, so renaming this would be its own mistake.
   */
  it("keeps the 0.3 method name, because 1.0 did", () => {
    expect(body()["method"]).toBe("message/send");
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
   * `id` is what 1.0 calls it; `taskId` is what deployed callers read.
   * Dropping `taskId` would strand every caller written against the old reply
   * for no protocol gain: an unexpected extra member is legal, a missing
   * expected one is not.
   */
  it("carries both the spec id and the legacy taskId", () => {
    const r = buildTaskResult({ taskId: "t-1", text: "done" });
    expect(r["id"]).toBe("t-1");
    expect(r["taskId"]).toBe("t-1");
  });

  /** A sweep, not a field check — drift reappears wherever it is easiest. */
  it("contains no 0.3 spelling anywhere", () => {
    const blob = JSON.stringify(buildTaskResult({ taskId: "t-1", text: "done" }));
    for (const legacy of ['"kind"', '"mimeType"', '"completed"']) {
      expect(blob).not.toContain(legacy);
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
