/**
 * CPython's `json` module, both directions, where the two SDKs must agree
 * byte for byte.
 *
 * `pyJsonDumps` — serialize like CPython's `json.dumps(obj)` defaults, so the
 * two SDKs produce byte-identical text on the paths where serialized JSON
 * BECOMES the message (the `/a2a` params fallback when a request carries no
 * text part, and the probe runner's error-envelope fallback). The bytes
 * matter: this string is what the SizeLimitGuard measures, what the handler
 * receives, and what probe assertions run against.
 *
 * `pyRawDecode` — read like CPython's `json.JSONDecoder().raw_decode`, for
 * the self-evaluation verdict (see `pyRawDecode` below and evaluation.ts).
 *
 * Python defaults reproduced: item separator `", "`, key separator `": "`,
 * `ensure_ascii=True` (every char from U+007F upward escaped as `\uXXXX`;
 * astral chars as surrogate-pair escapes, which per-code-unit escaping
 * yields for free).
 *
 * Known residual divergences (documented in DESIGN.md, unreachable for
 * conformant Gjallar traffic): V8 reorders integer-like object keys at
 * JSON.parse time before we ever see the object, and JS cannot distinguish a
 * JSON `1.0` from `1` (Python re-emits `1.0`). Both require a caller to send
 * integer-like keys or float-typed numbers in a message with no text part.
 */

const NON_ASCII = new RegExp("[\\u007f-\\uffff]", "g");

function pyString(s: string): string {
  // Python's ensure_ascii escapes every char from U+007F (DEL) upward.
  return JSON.stringify(s).replace(
    NON_ASCII,
    (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"),
  );
}

export function pyJsonDumps(value: unknown): string {
  if (value === null || value === undefined) return "null";
  switch (typeof value) {
    case "string":
      return pyString(value);
    case "number":
      if (!Number.isFinite(value)) {
        // Python emits Infinity/NaN literals by default; JSON.parse can never
        // produce them from wire input, so this branch only guards misuse.
        return Number.isNaN(value) ? "NaN" : value > 0 ? "Infinity" : "-Infinity";
      }
      return String(value);
    case "boolean":
      return value ? "true" : "false";
    default:
      break;
  }
  if (Array.isArray(value)) {
    return "[" + value.map(pyJsonDumps).join(", ") + "]";
  }
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).map(
      ([k, v]) => `${pyString(k)}: ${pyJsonDumps(v)}`,
    );
    return "{" + entries.join(", ") + "}";
  }
  // Functions/symbols/bigints cannot arrive via JSON.parse; fail loudly
  // rather than emit something Python never would.
  throw new TypeError(`pyJsonDumps: unsupported value type ${typeof value}`);
}

// ---------------------------------------------------------------------------
// pyRawDecode — CPython's `json.JSONDecoder().raw_decode(text, start)`.
// ---------------------------------------------------------------------------

/**
 * Deepest nesting read. This decoder recurses, and Node's default stack
 * overflows at a few thousand levels. CPython has no fixed figure: its
 * scanner raises `RecursionError` near 1000 levels on 3.11 and only past tens
 * of thousands on 3.12+ (DESIGN.md, accepted deviations).
 */
export const MAX_DECODE_DEPTH = 1000;

/**
 * JSON nested deeper than `MAX_DECODE_DEPTH` — this port's counterpart of
 * CPython's `RecursionError`, which is not the `ValueError` of undecodable
 * text.
 */
export class JsonTooDeep extends RangeError {
  constructor() {
    super(`JSON nested deeper than ${MAX_DECODE_DEPTH} levels`);
    this.name = "JsonTooDeep";
  }
}

/**
 * `JSON.parse(text)`, but throws `JsonTooDeep` past `MAX_DECODE_DEPTH`, as
 * `pyRawDecode` does. `JSON.parse` has no depth limit, where CPython's
 * `json.loads` raises `RecursionError` at a version-dependent depth; the
 * nesting is counted first, so a deep body is refused before the parse spends
 * time building it.
 */
export function parseJsonWithinDepth(text: string): unknown {
  if (nestsPastDecodeDepth(text)) throw new JsonTooDeep();
  return JSON.parse(text) as unknown;
}

const QUOTE = 0x22;
const BACKSLASH = 0x5c;
const OPEN_BRACKET = 0x5b;
const CLOSE_BRACKET = 0x5d;
const OPEN_BRACE = 0x7b;
const CLOSE_BRACE = 0x7d;

/** Whether `text` opens a container deeper than `MAX_DECODE_DEPTH`, counting
 * only brackets outside strings. Text that is not JSON gets an answer too;
 * `JSON.parse` refuses it either way. */
function nestsPastDecodeDepth(text: string): boolean {
  let depth = 0;
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i);
    if (c === QUOTE) {
      i = closingQuote(text, i + 1);
    } else if (c === OPEN_BRACKET || c === OPEN_BRACE) {
      if (++depth > MAX_DECODE_DEPTH) return true;
    } else if (c === CLOSE_BRACKET || c === CLOSE_BRACE) {
      depth--;
    }
  }
  return false;
}

/** Index of the quote closing the string whose contents begin at `start`, or
 * `text.length` if none does. `indexOf` jumps the contents, where a loop over
 * each character made a long message ten times slower to check than to parse. */
function closingQuote(text: string, start: number): number {
  let quote = text.indexOf('"', start);
  while (quote !== -1 && isEscaped(text, quote, start)) quote = text.indexOf('"', quote + 1);
  return quote === -1 ? text.length : quote;
}

/** Whether an odd run of backslashes, inside the string, sits right before `index`. */
function isEscaped(text: string, index: number, start: number): boolean {
  let backslashes = 0;
  for (let i = index - 1; i >= start && text.charCodeAt(i) === BACKSLASH; i--) backslashes++;
  return backslashes % 2 === 1;
}

/**
 * The JSON value that starts exactly at `start` and the index just past it,
 * or null where CPython's `raw_decode` raises `ValueError`. Text after the
 * value is not an error, so a caller can try every `{` in a model's reply as
 * the Python SDK does.
 *
 * A port of CPython's C scanner rather than a wrapper of `JSON.parse`, which
 * cannot stop at the end of a value and refuses the `NaN`, `Infinity` and
 * `-Infinity` that Python reads. The grammar is otherwise `JSON.parse`'s:
 * strict strings (no raw control characters), the JSON number syntax, and
 * space, tab, newline and carriage return as whitespace. Like CPython it
 * gives up at the first character that cannot continue the value, so trying
 * a start inside `{{{{…` costs one step, not a scan to the end. Objects are
 * built with `Object.fromEntries`: a `"__proto__"` key is an own key like any
 * other, and the last of a repeated key wins, as in a Python dict.
 *
 * Throws `JsonTooDeep` past `MAX_DECODE_DEPTH`, where CPython would raise
 * `RecursionError` at a depth that depends on its version.
 */
export function pyRawDecode(text: string, start: number): { value: unknown; end: number } | null {
  const scanned = scanValue(text, start, 0);
  if (scanned === TOO_DEEP) throw new JsonTooDeep();
  return scanned === NOT_JSON ? null : { value: scanned[0], end: scanned[1] };
}

// A failed start is routine — every `{` in a reply is tried — so a failure is
// returned up the scanner, never thrown: unwinding a thousand-frame stack by
// exception at each failed start made the worst reply ten times slower.
const NOT_JSON = Symbol("not JSON at this position");
const TOO_DEEP = Symbol("nested deeper than MAX_DECODE_DEPTH");

type Scanned<T = unknown> = readonly [value: T, end: number];
type Scan = Scanned | typeof NOT_JSON | typeof TOO_DEEP;

const SIMPLE_ESCAPES: ReadonlyMap<string, string> = new Map([
  ['"', '"'],
  ["\\", "\\"],
  ["/", "/"],
  ["b", "\b"],
  ["f", "\f"],
  ["n", "\n"],
  ["r", "\r"],
  ["t", "\t"],
]);
const HEX4 = /^[0-9a-fA-F]{4}$/;
// CPython's NUMBER_RE; `\d` without the `u` flag is ASCII only, as in C.
const NUMBER = /-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?/y;
// sys.int_info.default_max_str_digits: the longest integer literal, sign not
// counted, that CPython's int() will convert.
const MAX_INT_DIGITS = 4300;

function scanValue(text: string, index: number, depth: number): Scan {
  switch (text[index]) {
    case '"':
      return scanString(text, index + 1);
    case "{":
      return depth < MAX_DECODE_DEPTH ? scanObject(text, index + 1, depth + 1) : TOO_DEEP;
    case "[":
      return depth < MAX_DECODE_DEPTH ? scanArray(text, index + 1, depth + 1) : TOO_DEEP;
    case "n":
      if (text.startsWith("null", index)) return [null, index + 4];
      break;
    case "t":
      if (text.startsWith("true", index)) return [true, index + 4];
      break;
    case "f":
      if (text.startsWith("false", index)) return [false, index + 5];
      break;
    case "N":
      if (text.startsWith("NaN", index)) return [Number.NaN, index + 3];
      break;
    case "I":
      if (text.startsWith("Infinity", index)) return [Number.POSITIVE_INFINITY, index + 8];
      break;
    case "-":
      if (text.startsWith("-Infinity", index)) return [Number.NEGATIVE_INFINITY, index + 9];
      break;
    default:
      break;
  }
  return scanNumber(text, index);
}

function scanNumber(text: string, index: number): Scanned<number> | typeof NOT_JSON {
  NUMBER.lastIndex = index;
  const literal = NUMBER.exec(text)?.[0];
  if (literal === undefined) return NOT_JSON;
  const isInteger = !/[.eE]/.test(literal);
  // CPython converts an integer literal with int(), which refuses one of more
  // than sys.int_info.default_max_str_digits digits: the value is not JSON to
  // json.loads, so the object around it is not JSON here either.
  if (isInteger && literal.length - (literal.startsWith("-") ? 1 : 0) > MAX_INT_DIGITS) {
    return NOT_JSON;
  }
  const number = Number(literal);
  // "-0" reads as a Python int, which has no negative zero; "-0.0" keeps it.
  return [number === 0 && isInteger ? 0 : number, index + literal.length];
}

function scanString(text: string, index: number): Scanned<string> | typeof NOT_JSON {
  let decoded = "";
  let chunkStart = index;
  let i = index;
  while (i < text.length) {
    const code = text.charCodeAt(i);
    if (code === 0x22) return [decoded + text.slice(chunkStart, i), i + 1]; // closing quote
    if (code < 0x20) return NOT_JSON; // strict: a raw control character
    if (code !== 0x5c) {
      i += 1;
      continue;
    }
    decoded += text.slice(chunkStart, i);
    const escape = text[i + 1] ?? "";
    if (escape === "u") {
      // CPython also wants a character after the four digits, as a valid
      // string always has: its closing quote.
      const hex = text.slice(i + 2, i + 6);
      if (!HEX4.test(hex) || i + 6 >= text.length) return NOT_JSON;
      // Surrogate halves are kept as UTF-16 units, so a pair joins itself.
      decoded += String.fromCharCode(Number.parseInt(hex, 16));
      i += 6;
    } else {
      const char = SIMPLE_ESCAPES.get(escape);
      if (char === undefined) return NOT_JSON;
      decoded += char;
      i += 2;
    }
    chunkStart = i;
  }
  return NOT_JSON; // unterminated
}

function scanObject(text: string, index: number, depth: number): Scan {
  const entries: Array<[string, unknown]> = [];
  let i = skipSpace(text, index);
  if (text[i] === "}") return [{}, i + 1];
  for (;;) {
    if (text[i] !== '"') return NOT_JSON;
    const key = scanString(text, i + 1);
    if (key === NOT_JSON) return NOT_JSON;
    i = skipSpace(text, key[1]);
    if (text[i] !== ":") return NOT_JSON;
    const member = scanValue(text, skipSpace(text, i + 1), depth);
    if (typeof member === "symbol") return member;
    entries.push([key[0], member[0]]);
    i = skipSpace(text, member[1]);
    if (text[i] === "}") return [Object.fromEntries(entries), i + 1];
    if (text[i] !== ",") return NOT_JSON;
    i = skipSpace(text, i + 1);
  }
}

function scanArray(text: string, index: number, depth: number): Scan {
  const items: unknown[] = [];
  let i = skipSpace(text, index);
  if (text[i] === "]") return [items, i + 1];
  for (;;) {
    const item = scanValue(text, i, depth);
    if (typeof item === "symbol") return item;
    items.push(item[0]);
    i = skipSpace(text, item[1]);
    if (text[i] === "]") return [items, i + 1];
    if (text[i] !== ",") return NOT_JSON;
    i = skipSpace(text, i + 1);
  }
}

/** JSON whitespace only: space, tab, newline, carriage return. */
function skipSpace(text: string, index: number): number {
  let i = index;
  for (;;) {
    const code = text.charCodeAt(i);
    if (code !== 0x20 && code !== 0x09 && code !== 0x0a && code !== 0x0d) return i;
    i += 1;
  }
}
