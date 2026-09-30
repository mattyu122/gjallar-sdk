/**
 * pyJsonDumps must match CPython json.dumps(obj) byte-for-byte on the paths
 * where serialized JSON becomes the handler's message (the /a2a params
 * fallback and the probe error-envelope fallback). Expected strings below are
 * the literal output of `../.venv/bin/python -c "import json; print(json.dumps(x))"`
 * — regenerate them there if this ever fails.
 */
import { describe, expect, it } from "vitest";

import { JsonTooDeep, MAX_DECODE_DEPTH, parseJsonWithinDepth, pyJsonDumps, pyRawDecode } from "../src/pyjson.js";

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

/**
 * pyRawDecode must read what CPython's json.JSONDecoder().raw_decode reads,
 * and refuse what it refuses: the self-evaluation verdict is found by trying
 * it at every `{` of a model's reply (see evaluation.ts). Expected values are
 * CPython's own results for the same text.
 */
describe("pyRawDecode — CPython raw_decode parity", () => {
  it("reads the value at the start and stops at its end, ignoring what follows", () => {
    expect(pyRawDecode('say {"a": [1, 2.5, "x"]} thanks', 4)).toEqual({
      value: { a: [1, 2.5, "x"] },
      end: 24,
    });
  });

  it("reads NaN, Infinity and -Infinity, which JSON.parse refuses", () => {
    expect(pyRawDecode('{"a": NaN, "b": Infinity, "c": -Infinity}', 0)?.value).toEqual({
      a: Number.NaN,
      b: Number.POSITIVE_INFINITY,
      c: Number.NEGATIVE_INFINITY,
    });
  });

  it.each([
    '{"a": 1,}',
    "{'a': 1}",
    '{"a": "tab\there"}',
    '{"a": "\\x"}',
    '{"a": "\\u12"}',
    '{"a": 01}',
    '{"a" 1}',
    '{"a": tru}',
    '{"a": 1',
    "{{",
  ])("refuses %j as Python's strict scanner does", (text) => {
    expect(pyRawDecode(text, 0)).toBeNull();
  });

  it("keeps a __proto__ key as an own key, and the last of a repeated key", () => {
    const value = pyRawDecode('{"__proto__": {"x": 1}, "k": 1, "k": 2}', 0)?.value as Record<
      string,
      unknown
    >;

    expect(Object.getPrototypeOf(value)).toBe(Object.prototype);
    expect(Object.hasOwn(value, "__proto__")).toBe(true);
    expect(value["k"]).toBe(2);
  });

  it("reads -0 as Python's int 0, and -0.0 as negative zero", () => {
    expect(Object.is(pyRawDecode("-0", 0)?.value, 0)).toBe(true);
    expect(Object.is(pyRawDecode("-0.0", 0)?.value, -0)).toBe(true);
  });

  it("throws JsonTooDeep past its depth cap instead of overflowing the stack", () => {
    const deepest = "[".repeat(MAX_DECODE_DEPTH) + "]".repeat(MAX_DECODE_DEPTH);

    expect(pyRawDecode(deepest, 0)?.end).toBe(deepest.length);
    expect(() => pyRawDecode("[".repeat(MAX_DECODE_DEPTH + 1), 0)).toThrow(JsonTooDeep);
  });
});

describe("parseJsonWithinDepth — JSON.parse with pyRawDecode's depth cap", () => {
  const nested = (depth: number): string => "[".repeat(depth) + "]".repeat(depth);

  it("reads up to MAX_DECODE_DEPTH levels and throws JsonTooDeep one past it", () => {
    expect(parseJsonWithinDepth(nested(MAX_DECODE_DEPTH))).toBeInstanceOf(Array);
    expect(() => parseJsonWithinDepth(nested(MAX_DECODE_DEPTH + 1))).toThrow(JsonTooDeep);
    const deepObject = '{"a":'.repeat(MAX_DECODE_DEPTH + 1) + "1" + "}".repeat(MAX_DECODE_DEPTH + 1);
    expect(() => parseJsonWithinDepth(deepObject)).toThrow(JsonTooDeep);
  });

  it("measures depth, not count: siblings do not add up", () => {
    expect(parseJsonWithinDepth("[" + "[],".repeat(5_000) + "[]]")).toHaveLength(5_001);
  });

  it("does not count brackets inside strings, escaped quotes included", () => {
    const brackets = "[".repeat(MAX_DECODE_DEPTH + 1);
    expect(parseJsonWithinDepth(JSON.stringify({ text: brackets }))).toEqual({ text: brackets });
    expect(parseJsonWithinDepth(JSON.stringify({ text: `\\"${brackets}` }))).toEqual({ text: `\\"${brackets}` });
  });

  it("counts brackets after a string that ends in an escaped backslash", () => {
    // `["\\", [[…]]]`: the string holds one backslash; its closing quote is real.
    expect(() => parseJsonWithinDepth('["\\\\",' + nested(MAX_DECODE_DEPTH) + "]")).toThrow(JsonTooDeep);
  });

  it("throws JSON.parse's SyntaxError for text that is not JSON", () => {
    expect(() => parseJsonWithinDepth("{not json")).toThrow(SyntaxError);
  });
});
