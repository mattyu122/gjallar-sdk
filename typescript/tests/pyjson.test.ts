/**
 * pyJsonDumps must match CPython json.dumps(obj) byte-for-byte on the paths
 * where serialized JSON becomes the handler's message (the /a2a params
 * fallback and the probe error-envelope fallback). Expected strings below are
 * the literal output of `../.venv/bin/python -c "import json; print(json.dumps(x))"`
 * — regenerate them there if this ever fails.
 */
import { describe, expect, it } from "vitest";

import { pyJsonDumps } from "../src/pyjson.js";

describe("pyJsonDumps — CPython json.dumps parity", () => {
  it("uses ', ' and ': ' separators (not compact)", () => {
    expect(pyJsonDumps({ sessionId: "x" })).toBe('{"sessionId": "x"}');
    expect(pyJsonDumps({ a: 1, b: 2 })).toBe('{"a": 1, "b": 2}');
    expect(pyJsonDumps([1, 2, 3])).toBe("[1, 2, 3]");
  });

  it("escapes every non-ASCII char (ensure_ascii)", () => {
    // json.dumps("日本語") -> "日本語"
    expect(pyJsonDumps("日本語")).toBe('"\\u65e5\\u672c\\u8a9e"');
    // json.dumps("café") -> "café"
    expect(pyJsonDumps("café")).toBe('"caf\\u00e9"');
    // U+007F (DEL) is escaped by Python but NOT by JSON.stringify
    expect(pyJsonDumps("\x7f")).toBe('"\\u007f"');
  });

  it("matches Python on a nested realistic envelope", () => {
    const v = { metadata: { gjallar: { intent: "self_evaluate" } }, text: "café" };
    expect(pyJsonDumps(v)).toBe(
      '{"metadata": {"gjallar": {"intent": "self_evaluate"}}, "text": "caf\\u00e9"}',
    );
  });

  it("handles null, booleans, and nested arrays like Python", () => {
    expect(pyJsonDumps({ a: [true, null, "x"] })).toBe('{"a": [true, null, "x"]}');
    expect(pyJsonDumps(null)).toBe("null");
  });
});
