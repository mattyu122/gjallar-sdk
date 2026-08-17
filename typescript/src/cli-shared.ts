/**
 * Shared CLI helpers used by more than one `gjallar` command.
 *
 * Extracted from cli.ts so each command lives in its own module under
 * commands/ and cli.ts stays a thin dispatcher. Behaviour is unchanged —
 * these are the same helpers, just importable.
 */

// Threshold table:
//   card fetch:     <1s OK, 1-3s WARN, >5s/non-200/invalid-JSON FAIL
//   message/send:   no time threshold (variable by handler), only shape FAIL
//   unknown method: must return JSON-RPC error -32601
export const CARD_OK_S = 1.0;
export const CARD_WARN_S = 3.0;
export const CARD_FAIL_S = 5.0;

export const JSON_HEADERS = { "content-type": "application/json" } as const;

export const print = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

/** Python's `repr()` for strings (quotes + escapes) — CLI diagnostics only. */
export function pyRepr(s: string): string {
  const body = s.replace(/\\/g, "\\\\");
  if (body.includes("'") && !body.includes('"')) return `"${body}"`;
  return `'${body.replace(/'/g, "\\'")}'`;
}

export function isDict(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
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

export function isLocalhost(url: string): boolean {
  let host: string;
  try {
    host = new URL(url).hostname.toLowerCase();
  } catch {
    return false;
  }
  host = host.replace(/^\[/, "").replace(/\]$/, ""); // [::1] → ::1
  return (
    host === "localhost" ||
    host === "127.0.0.1" ||
    host === "::1" ||
    host.endsWith(".localhost")
  );
}

export function origin(url: string): string {
  try {
    const u = new URL(url);
    return `${u.protocol}//${u.host}`;
  } catch {
    // Python's urlparse never throws — an unparsable URL yields "://".
    return "://";
  }
}

/** Port of `shlex.quote` — shell-quote user-controlled URLs displayed in
 * copy-pasteable commands, defense-in-depth so `http://h$(evil)` doesn't
 * display as a live shell substitution. */
export function shellQuote(s: string): string {
  if (s === "") return "''";
  if (/^[\w@%+=:,./-]+$/.test(s)) return s;
  return `'${s.replace(/'/g, `'"'"'`)}'`;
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
