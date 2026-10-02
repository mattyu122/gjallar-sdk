/**
 * Shared CLI helpers used by more than one `gjallar` command.
 *
 * Extracted from cli.ts so each command lives in its own module under
 * commands/ and cli.ts stays a thin dispatcher. Behaviour is unchanged —
 * these are the same helpers, just importable.
 */

import { parse, sep } from "node:path";

// Threshold table:
//   card fetch:     <1s OK, 1-3s WARN, >5s/non-200/invalid-JSON FAIL
//   send:           no time threshold (variable by handler), only shape FAIL
//   unknown method: must return JSON-RPC error -32601
export const CARD_OK_S = 1.0;
export const CARD_WARN_S = 3.0;
export const CARD_FAIL_S = 5.0;

export const JSON_HEADERS = { "content-type": "application/json" } as const;

export const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

// `str.isprintable()` is false for exactly these categories, and `repr()`
// escapes every non-ASCII character it is false for.
const NOT_PRINTABLE = /^[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}]$/u;

const hex = (codePoint: number, width: number): string => codePoint.toString(16).padStart(width, "0");

/** Python's `repr()` of a string — its choice of quote and its escapes, code
 * point by code point — for CLI diagnostics. */
export function pyRepr(s: string): string {
  const quote = s.includes("'") && !s.includes('"') ? '"' : "'";
  let out = quote;
  for (const ch of s) {
    const cp = ch.codePointAt(0) ?? 0;
    if (ch === quote || ch === "\\") out += `\\${ch}`;
    else if (ch === "\t") out += "\\t";
    else if (ch === "\n") out += "\\n";
    else if (ch === "\r") out += "\\r";
    else if (cp < 0x20 || cp === 0x7f) out += `\\x${hex(cp, 2)}`;
    else if (cp < 0x7f || !NOT_PRINTABLE.test(ch)) out += ch;
    else if (cp <= 0xff) out += `\\x${hex(cp, 2)}`;
    else if (cp <= 0xffff) out += `\\u${hex(cp, 4)}`;
    else out += `\\U${hex(cp, 8)}`;
  }
  return out + quote;
}

/** Python's `repr()` of a value `json.loads` returned: what `{body!r}` prints.
 * `JSON.parse` keeps no difference between `1` and `1.0`, so a number prints
 * as JavaScript writes it (DESIGN.md, Accepted deviations). */
export function pyReprJson(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "string") return pyRepr(value);
  if (Array.isArray(value)) return `[${value.map((item) => pyReprJson(item)).join(", ")}]`;
  if (isDict(value)) {
    const items = Object.entries(value).map(([key, item]) => `${pyRepr(key)}: ${pyReprJson(item)}`);
    return `{${items.join(", ")}}`;
  }
  return String(value);
}

/** Python's `str()` of such a value — what `{value}` prints: a string as it
 * is, anything else as its repr, and an absent member as `None`. */
export function pyStr(value: unknown): string {
  return typeof value === "string" ? value : pyReprJson(value);
}

export function isDict(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Python truthiness — what `if value:` and `a or b` test: an empty object or
 * array is falsy there, though truthy in JS. */
export function pyTruthy(value: unknown): boolean {
  if (Array.isArray(value)) return value.length > 0;
  if (isDict(value)) return Object.keys(value).length > 0;
  return Boolean(value);
}

/** Python's `f"{type(exc).__name__}: {exc}"`, plus the fetch-failure `cause`
 * (Node buries the useful ECONNREFUSED under TypeError("fetch failed")). */
export function excLabel(exc: unknown): string {
  if (exc instanceof Error) {
    const cause = (exc as { cause?: unknown }).cause;
    const causeMsg = cause instanceof Error ? `: ${cause.message}` : "";
    return `${exc.constructor.name}: ${exc.message}${causeMsg}`;
  }
  return String(exc);
}

// URLs are read as Python's `urllib.parse` reads them: as written. The WHATWG
// `URL` class normalises — it lowercases the host, drops a default port and
// user info, and expands `127.1` to 127.0.0.1 — so the same URL could pass one
// CLI's checks and fail the other's.

/** `urlsplit(url)`'s scheme, lowercased, and its netloc exactly as written. */
function urlSplit(url: string): { scheme: string; netloc: string } {
  // urlsplit first drops leading C0 controls and spaces, and every tab, CR, LF.
  let rest = url.replace(/^[\x00-\x20]+/, "").replace(/[\t\r\n]/g, "");
  let scheme = "";
  const colon = rest.indexOf(":");
  if (colon > 0 && /^[A-Za-z][A-Za-z0-9+.-]*$/.test(rest.slice(0, colon))) {
    scheme = rest.slice(0, colon).toLowerCase();
    rest = rest.slice(colon + 1);
  }
  const netloc = rest.startsWith("//") ? (/^\/\/([^/?#]*)/.exec(rest)?.[1] ?? "") : "";
  return { scheme, netloc };
}

/** The netloc's host and port text, split as Python's `_hostinfo` splits it. */
function hostInfo(url: string): { hostname: string; port: string } {
  const { netloc } = urlSplit(url);
  const info = netloc.slice(netloc.lastIndexOf("@") + 1);
  const open = info.indexOf("[");
  const [hostname, rest] = open < 0 ? splitAt(info, ":") : splitAt(info.slice(open + 1), "]");
  const port = open < 0 ? rest : splitAt(rest, ":")[1];
  return { hostname, port };
}

/** `str.partition(sep)` without the separator. */
function splitAt(s: string, sep: string): [before: string, after: string] {
  const at = s.indexOf(sep);
  return at < 0 ? [s, ""] : [s.slice(0, at), s.slice(at + sep.length)];
}

export function isLocalhost(url: string): boolean {
  const host = hostInfo(url).hostname.toLowerCase();
  return (
    host === "localhost" ||
    host === "127.0.0.1" ||
    host === "::1" ||
    host.endsWith(".localhost")
  );
}

/** `f"{p.scheme}://{p.netloc}"` for `p = urlparse(url)` — "://" when the URL
 * has neither. */
export function origin(url: string): string {
  const { scheme, netloc } = urlSplit(url);
  return `${scheme}://${netloc}`;
}

/** `urlparse(url).port`: the port as written, or null when there is none.
 * Python raises on one that is not a number from 0 to 65535, where this
 * answers null. */
export function urlPort(url: string): number | null {
  const { port } = hostInfo(url);
  if (!/^[0-9]+$/.test(port)) return null;
  const n = Number(port);
  return n <= 65535 ? n : null;
}

/** Port of `shlex.quote` — shell-quote user-controlled URLs displayed in
 * copy-pasteable commands, defense-in-depth so `http://h$(evil)` doesn't
 * display as a live shell substitution. */
export function shellQuote(s: string): string {
  if (s === "") return "''";
  if (/^[\w@%+=:,./-]+$/.test(s)) return s;
  return `'${s.replace(/'/g, `'"'"'`)}'`;
}

/**
 * `p` as Python's pathlib prints it, so a path the operator typed is named
 * the same in both SDKs: repeated separators and `.` parts dropped, no
 * trailing separator, `.` for nothing left. `..` stays, as pathlib never
 * resolves it (Node's `normalize` would), and POSIX keeps exactly two
 * leading slashes, as pathlib does.
 */
export function pathlibForm(p: string): string {
  const { root } = parse(p);
  const lead = sep === "/" && /^\/\/(?!\/)/.test(p) ? "//" : root.replace(/[\\/]/g, sep);
  const parts = p
    .slice(root.length)
    .split(sep === "/" ? "/" : /[\\/]/)
    .filter((part) => part !== "" && part !== ".");
  return lead + parts.join(sep) || ".";
}

export function stripTrailingSlashes(url: string): string {
  return url.replace(/\/+$/, "");
}

export async function postJson(
  url: string,
  body: Record<string, unknown>,
  timeoutMs: number,
  extraHeaders?: Record<string, string>,
): Promise<Response> {
  return fetch(url, {
    method: "POST",
    headers: { ...JSON_HEADERS, ...(extraHeaders ?? {}) },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(timeoutMs),
  });
}
