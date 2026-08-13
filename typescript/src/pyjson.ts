/**
 * `pyJsonDumps` — serialize like CPython's `json.dumps(obj)` defaults, so the
 * two SDKs produce byte-identical text on the paths where serialized JSON
 * BECOMES the message (the `/a2a` params fallback when a request carries no
 * text part, and the probe runner's error-envelope fallback). The bytes
 * matter: this string is what the SizeLimitGuard measures, what the handler
 * receives, and what probe assertions run against.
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
