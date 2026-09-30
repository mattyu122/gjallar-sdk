/**
 * SDK device-code authentication (RFC 8628).
 *
 * Port of the Python SDK's `auth.py`. The credentials file is interchangeable
 * with the Python CLI's — same path, same JSON keys and values — so
 * `gjallar login` from either SDK authenticates the other. The bytes differ
 * (DESIGN.md, "Accepted deviations"); the repo's
 * `tests/vectors/credentials.json` pins what each SDK writes and reads.
 *
 * Stored at `$XDG_CONFIG_HOME/gjallar/credentials.json` (defaults to
 * `~/.config/gjallar/credentials.json`). Directory mode 0700, file mode 0600 —
 * only the owner can read it. It holds a bearer token; the modes are a
 * security requirement, not a nicety.
 *
 * Public API:
 *   - deviceLogin(opts)        — full interactive flow
 *   - loadToken()              — read from credentials file (null if absent)
 *   - refreshIfNeeded(token)   — refresh transparently if near expiry
 *   - logout(token)            — server revoke + delete local file
 *   - saveToken/deleteToken    — the persistence primitives
 *   - AuthToken / AuthError
 *
 * The token value is never logged, never printed, and never put in an error
 * message.
 */

import { spawn } from "node:child_process";
import { chmodSync, mkdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir, hostname } from "node:os";
import { join } from "node:path";

import { logger } from "./logger.js";

/** Poll cadence when the server does not send an `interval`. */
export const DEFAULT_POLL_INTERVAL_S = 2.0;
/** Device-code TTL assumed when the server omits `expires_in_s`. */
export const DEFAULT_DEVICE_TTL_S = 600;
/** Refresh when the access token is within a day of expiry. */
export const REFRESH_LEAD_S = 24 * 3600;
/** Per-request HTTP timeout for the auth endpoints. */
export const HTTP_TIMEOUT_S = 10.0;
/** RFC 8628 §3.5: on `slow_down`, back off by 5s and keep polling. */
export const SLOW_DOWN_INCREMENT_S = 5.0;

const DEVELOPMENT_API_BASE = "http://localhost:8000";
const PRODUCTION_API_BASE = "https://api.gjallarai.com";

/** Persisted access + refresh pair for one CLI session. */
export interface AuthToken {
  readonly accessToken: string;
  readonly refreshToken: string;
  readonly expiresAt: Date;
  readonly accountId: string;
  readonly email: string | null;
}

/** Login / refresh / revoke failure that the CLI should surface. */
export class AuthError extends Error {
  readonly reason: string;
  readonly detail: string;

  constructor(reason: string, detail = "") {
    super(detail ? `${reason}: ${detail}` : reason);
    this.name = "AuthError";
    this.reason = reason;
    this.detail = detail;
  }
}

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

/** Python's `f"{type(exc).__name__}: {exc}"`, plus the `cause` Node buries
 * under `TypeError: fetch failed` (that's where ECONNREFUSED lives). */
function excLabel(exc: unknown): string {
  if (exc instanceof Error) {
    const cause = (exc as { cause?: unknown }).cause;
    const causeMsg = cause instanceof Error ? `: ${cause.message}` : "";
    return `${exc.constructor.name}: ${exc.message}${causeMsg}`;
  }
  return String(exc);
}

function isDict(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function stripTrailingSlashes(url: string): string {
  return url.replace(/\/+$/, "");
}

const defaultSleep = (ms: number): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, ms);
  });

/**
 * Resolve the Gjallar API base URL — same resolution order as Python's
 * `gjallar._api_base._api_base()`:
 *   1. `GJALLAR_API_BASE` — explicit override, wins everything.
 *   2. `GJALLAR_ENV=development` — shortcut to `http://localhost:8000`.
 *   3. Default — `https://api.gjallarai.com`.
 *
 * Production-first as of 0.20.0. Everyone who installs this package from npm
 * hits the default path and almost none of them run a Gjallar backend on their
 * own machine, so a localhost default handed every one of them a connection
 * refused on their first command. Localhost is now opted INTO.
 *
 * Only the word `development` selects localhost; a typo lands on production,
 * which fails visibly (a real server answers) rather than invisibly.
 *
 * This is the ONLY place that resolves a backend URL in this package — there
 * is no telemetry module here to carry a second copy. Python once had one, and
 * the copy had silently dropped `GJALLAR_API_BASE`, so operators pointed at a
 * private backend kept posting CLI usage to public production. If a telemetry
 * (or any other) subsystem is ever added here, call this function; do not
 * restate the order.
 */
export function apiBase(): string {
  const explicit = process.env["GJALLAR_API_BASE"];
  if (explicit) return stripTrailingSlashes(explicit);
  if ((process.env["GJALLAR_ENV"] ?? "").toLowerCase() === "development") {
    return stripTrailingSlashes(DEVELOPMENT_API_BASE);
  }
  return stripTrailingSlashes(PRODUCTION_API_BASE);
}

// ---------------------------------------------------------------------------
// Filesystem
// ---------------------------------------------------------------------------

/**
 * Directory holding `credentials.json`.
 *
 * `$XDG_CONFIG_HOME/gjallar` when set (all platforms, exactly like Python).
 * Otherwise `~/.config/gjallar` on POSIX — the same path the Python CLI uses,
 * so both SDKs share one login. On Windows, where `~/.config` is not a
 * convention, `%APPDATA%\gjallar` is used when available.
 */
export function credentialsDir(): string {
  const xdg = process.env["XDG_CONFIG_HOME"];
  if (xdg) return join(xdg, "gjallar");
  if (process.platform === "win32") {
    const appData = process.env["APPDATA"];
    if (appData) return join(appData, "gjallar");
  }
  return join(homedir(), ".config", "gjallar");
}

/** Absolute path of the credentials file. */
export function credentialsPath(): string {
  return join(credentialsDir(), "credentials.json");
}

/** `chmod` that no-ops where the platform has no POSIX modes. */
function chmodQuiet(path: string, mode: number): void {
  if (process.platform === "win32") return;
  try {
    chmodSync(path, mode);
  } catch (exc) {
    logger.debug(`could not chmod ${path}: ${excLabel(exc)}`);
  }
}

function isFile(path: string): boolean {
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

/** Coerce an ISO-8601 timestamp (with or without a `Z`) into a Date. */
function parseIsoDate(raw: unknown): Date | null {
  if (typeof raw !== "string" || raw.trim() === "") return null;
  const parsed = new Date(raw);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

/** UTC with the offset Python's `datetime.isoformat()` writes: `+00:00`, not
 * `Z`. The fraction is not Python's — always three digits here, six or none
 * there; each SDK reads the other's (DESIGN.md, "Accepted deviations"). */
function isoWithOffset(date: Date): string {
  return date.toISOString().replace(/Z$/, "+00:00");
}

/**
 * Read the persisted token, or null if absent / malformed.
 *
 * Does NOT verify expiry — that's the caller's job (`refreshIfNeeded` handles
 * it transparently). The server is the final arbiter of validity.
 */
/**
 * Non-interactive credential. Set by CI, containers, and anywhere a browser
 * cannot open; takes precedence over the file written by `gjallar login`.
 */
export const TOKEN_ENV = "GJALLAR_API_TOKEN";

/**
 * Read the caller's credentials, or null if absent / malformed.
 *
 * `GJALLAR_API_TOKEN` wins over the credentials file: every account-gated
 * command has to work somewhere the device-code flow cannot run. The env token
 * is deliberately non-refreshable (empty `refreshToken`) — whatever issued it
 * owns its lifetime, and `refreshIfNeeded` short-circuits on it.
 */
export function loadToken(): AuthToken | null {
  const envToken = (process.env[TOKEN_ENV] ?? "").trim();
  if (envToken) {
    return {
      accessToken: envToken,
      refreshToken: "",
      expiresAt: new Date(8_640_000_000_000_000),
      accountId: "env",
      email: null,
    };
  }
  const path = credentialsPath();
  if (!isFile(path)) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(readFileSync(path, "utf-8"));
  } catch {
    return null;
  }
  if (!isDict(raw)) return null;
  const accessToken = raw["access_token"];
  const refreshToken = raw["refresh_token"];
  const accountId = raw["account_id"];
  const expiresAt = parseIsoDate(raw["expires_at"]);
  if (typeof accessToken !== "string" || typeof refreshToken !== "string") return null;
  if (typeof accountId !== "string" && typeof accountId !== "number") return null;
  if (expiresAt === null) return null;
  const email = raw["email"];
  return {
    accessToken,
    refreshToken,
    expiresAt,
    accountId: String(accountId),
    email: typeof email === "string" ? email : null,
  };
}

/**
 * Persist the token with directory mode 0700 and file mode 0600.
 *
 * Atomic: write a sibling `.tmp`, chmod it, then rename over the target — a
 * crash mid-write can never leave a truncated or world-readable credentials
 * file in place. The `.tmp` is a new file, created 0600: a reader who opened
 * a leftover `.tmp` while it was readable keeps the handle.
 */
export function saveToken(token: AuthToken): void {
  const dir = credentialsDir();
  const path = credentialsPath();
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  // mkdir's mode is masked by the process umask, and the directory may predate
  // this call — chmod is what actually guarantees 0700.
  chmodQuiet(dir, 0o700);

  const payload = {
    access_token: token.accessToken,
    refresh_token: token.refreshToken,
    expires_at: isoWithOffset(token.expiresAt),
    account_id: token.accountId,
    email: token.email,
  };
  const tmp = `${path}.tmp`;
  // A crashed run may have left a .tmp that others can read and may hold
  // open; the token goes into a new file ("wx"), never into that one. "wx"
  // also refuses a symlink planted at the .tmp's name.
  rmSync(tmp, { force: true });
  writeFileSync(tmp, `${JSON.stringify(payload, null, 2)}\n`, { mode: 0o600, flag: "wx" });
  // writeFileSync's `mode` is masked by the umask; chmod makes it exactly 0600.
  chmodQuiet(tmp, 0o600);
  renameSync(tmp, path);
  chmodQuiet(path, 0o600);
}

/** Remove the local credentials file (used by logout). No-op if absent. */
export function deleteToken(): void {
  const path = credentialsPath();
  try {
    rmSync(path, { force: true });
  } catch (exc) {
    logger.debug(`could not remove ${path}: ${excLabel(exc)}`);
  }
}

// ---------------------------------------------------------------------------
// HTTP
// ---------------------------------------------------------------------------

interface HttpResult {
  readonly status: number;
  readonly text: string;
}

async function postJson(
  url: string,
  body: Record<string, unknown>,
  timeoutS: number,
): Promise<HttpResult> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(Math.max(1, Math.round(timeoutS * 1000))),
  });
  return { status: response.status, text: await response.text() };
}

function parseJsonObject(text: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(text);
    return isDict(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

/** Build an AuthToken from a TokenResponse JSON payload. */
function tokenFromResponse(payload: Record<string, unknown>): AuthToken {
  const accessToken = payload["access_token"];
  const refreshToken = payload["refresh_token"];
  const accountId = payload["account_id"];
  for (const [field, value] of [
    ["access_token", accessToken],
    ["refresh_token", refreshToken],
    ["account_id", accountId],
  ] as const) {
    if (value === undefined || value === null) {
      throw new AuthError("malformed-response", `missing field '${field}' in token payload`);
    }
  }
  if (typeof accessToken !== "string" || typeof refreshToken !== "string") {
    throw new AuthError("malformed-response", "token payload fields have unexpected types");
  }
  const expiresAt = parseIsoDate(payload["expires_at"]);
  if (expiresAt === null) {
    throw new AuthError("malformed-response", "expires_at is missing or not an ISO-8601 timestamp");
  }
  const email = payload["email"];
  return {
    accessToken,
    refreshToken,
    expiresAt,
    accountId: String(accountId),
    email: typeof email === "string" ? email : null,
  };
}

// ---------------------------------------------------------------------------
// Browser launch
// ---------------------------------------------------------------------------

/** Append `?code=<user_code>` to the verification URI — the web `/cli-auth`
 * page reads it and pre-fills the form (one click, no typing). Preserves an
 * existing query string. */
export function withCodeQuery(verificationUri: string, userCode: string): string {
  const sep = verificationUri.includes("?") ? "&" : "?";
  return `${verificationUri}${sep}code=${encodeURIComponent(userCode)}`;
}

/** Only ever hand http(s) URLs to the platform opener. */
function isHttpUrl(url: string): boolean {
  try {
    const scheme = new URL(url).protocol;
    return scheme === "http:" || scheme === "https:";
  } catch {
    return false;
  }
}

/**
 * Best-effort browser launch. Never rejects, never throws.
 *
 * Uses the platform opener directly (no `shell: true`, so a hostile URL cannot
 * become a command) and resolves false in headless environments — CI, SSH
 * without DISPLAY, containers. The caller always prints the URL as the
 * canonical fallback, so a false here is cosmetic.
 *
 * Set `GJALLAR_NO_BROWSER=1` to skip the launch entirely.
 */
export async function openBrowser(url: string): Promise<boolean> {
  if (!isHttpUrl(url)) return false;
  if ((process.env["GJALLAR_NO_BROWSER"] ?? "").trim() !== "") return false;

  const [command, args]: [string, string[]] =
    process.platform === "darwin"
      ? ["open", [url]]
      : process.platform === "win32"
        ? // `start` is a cmd.exe builtin whose quoting rules are a minefield;
          // rundll32 takes the URL as a plain argv entry with no shell.
          ["rundll32", ["url.dll,FileProtocolHandler", url]]
        : ["xdg-open", [url]];

  return new Promise<boolean>((resolve) => {
    let settled = false;
    const finish = (ok: boolean): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(ok);
    };
    const timer = setTimeout(() => finish(false), 2000);
    try {
      const child = spawn(command, args, { detached: true, stdio: "ignore", shell: false });
      child.on("error", (exc) => {
        logger.debug(`could not open a browser (${command}): ${excLabel(exc)}`);
        finish(false);
      });
      child.on("spawn", () => {
        child.unref();
        finish(true);
      });
    } catch (exc) {
      logger.debug(`could not open a browser (${command}): ${excLabel(exc)}`);
      finish(false);
    }
  });
}

/** Best-effort short identifier for the current machine. */
export function hostHint(): string {
  let host: string;
  try {
    host = hostname() || "unknown-host";
  } catch {
    host = "unknown-host";
  }
  return host.slice(0, 120);
}

// ---------------------------------------------------------------------------
// Device-code flow
// ---------------------------------------------------------------------------

/** Server response to the device-authorization request. */
interface DeviceAuthorization {
  readonly deviceCode: string;
  readonly userCode: string;
  readonly verificationUri: string;
  readonly expiresInS: number;
  readonly intervalS: number | null;
}

export interface DeviceLoginOptions {
  hostHint?: string | null;
  commandHint?: string | null;
  frameworkHint?: string | null;
  /** Fallback cadence when the server sends no `interval`. */
  pollIntervalS?: number;
  timeoutS?: number;
  /** User-facing output sink (defaults to stdout). */
  print?: (line?: string) => void;
  /** Browser launcher — injected in tests. */
  openBrowser?: (url: string) => boolean | Promise<boolean>;
  /** Delay primitive — injected in tests. */
  sleep?: (ms: number) => Promise<void>;
}

const stdoutPrint = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

function positiveNumber(raw: unknown): number | null {
  if (typeof raw === "number" && Number.isFinite(raw) && raw > 0) return raw;
  if (typeof raw === "string" && raw.trim() !== "") {
    const n = Number(raw);
    if (Number.isFinite(n) && n > 0) return n;
  }
  return null;
}

async function requestDeviceCode(
  base: string,
  body: Record<string, unknown>,
  timeoutS: number,
): Promise<DeviceAuthorization> {
  let result: HttpResult;
  try {
    result = await postJson(`${base}/api/v1/sdk/auth/device`, body, timeoutS);
  } catch (exc) {
    throw new AuthError("network-error", `could not reach Gjallar: ${excLabel(exc)}`);
  }
  if (result.status !== 200) {
    throw new AuthError(
      "server-error",
      `device-code request failed: HTTP ${result.status} ${result.text.slice(0, 200)}`,
    );
  }
  const payload = parseJsonObject(result.text);
  if (payload === null) {
    throw new AuthError("malformed-response", "bad device-code payload: not a JSON object");
  }
  const deviceCode = payload["device_code"];
  const userCode = payload["user_code"];
  const verificationUri = payload["verification_uri"];
  if (
    typeof deviceCode !== "string" ||
    typeof userCode !== "string" ||
    typeof verificationUri !== "string" ||
    deviceCode === "" ||
    userCode === "" ||
    verificationUri === ""
  ) {
    throw new AuthError(
      "malformed-response",
      "bad device-code payload: missing device_code / user_code / verification_uri",
    );
  }
  // Python reads `expires_in_s`; `expires_in` is the RFC 8628 spelling and is
  // accepted as a fallback so either server dialect works.
  const rawTtl = payload["expires_in_s"] ?? payload["expires_in"];
  let expiresInS = DEFAULT_DEVICE_TTL_S;
  if (rawTtl !== undefined && rawTtl !== null) {
    const ttl = positiveNumber(rawTtl);
    if (ttl === null) {
      throw new AuthError("malformed-response", "bad device-code payload: expires_in_s is not a positive number");
    }
    expiresInS = Math.floor(ttl);
  }
  return {
    deviceCode,
    userCode,
    verificationUri,
    expiresInS,
    intervalS: positiveNumber(payload["interval"] ?? payload["interval_s"]),
  };
}

/**
 * Run the full device-code flow:
 *
 *   1. POST /api/v1/sdk/auth/device — get user_code + device_code
 *   2. Print the verification URL + user code, try to open a browser
 *   3. Poll /api/v1/sdk/auth/token until authorized / expired
 *   4. Save the token (0600) and return it
 *
 * Rejects with `AuthError` on network failure, timeout, denial, or expiry.
 */
export async function deviceLogin(options: DeviceLoginOptions = {}): Promise<AuthToken> {
  const base = apiBase();
  const print = options.print ?? stdoutPrint;
  const sleep = options.sleep ?? defaultSleep;
  const open = options.openBrowser ?? openBrowser;
  const timeoutS = options.timeoutS ?? HTTP_TIMEOUT_S;

  // --- Step 1: request device code -----------------------------------------
  const device = await requestDeviceCode(
    base,
    {
      host_hint: options.hostHint ?? hostHint(),
      command_hint: options.commandHint ?? "gjallar login",
      framework_hint: options.frameworkHint ?? null,
    },
    timeoutS,
  );

  // --- Step 2: surface instructions to the user ----------------------------
  print();
  print(`  Visit: ${device.verificationUri}`);
  print(`  Enter the code: ${device.userCode}`);
  print(`  (this code expires in ~${Math.floor(device.expiresInS / 60)} minutes)`);
  print();
  if (await open(withCodeQuery(device.verificationUri, device.userCode))) {
    print("  Opened your browser at the login page.");
  }
  print("  Waiting for authorization...");

  // --- Step 3: poll until authorized / expired -----------------------------
  let intervalS = device.intervalS ?? options.pollIntervalS ?? DEFAULT_POLL_INTERVAL_S;
  const deadline = performance.now() + device.expiresInS * 1000;
  const pollUrl = `${base}/api/v1/sdk/auth/token`;

  while (performance.now() < deadline) {
    let result: HttpResult;
    try {
      result = await postJson(pollUrl, { device_code: device.deviceCode }, timeoutS);
    } catch {
      // Transient network blip — keep polling within the deadline.
      await sleep(intervalS * 1000);
      continue;
    }

    if (result.status === 200) {
      const payload = parseJsonObject(result.text);
      if (payload === null) {
        throw new AuthError("malformed-response", "bad token payload: not a JSON object");
      }
      const token = tokenFromResponse(payload);
      saveToken(token);
      return token;
    }

    if (result.status === 400) {
      // RFC 8628 §3.5 puts the outcome in the body. Python treats every 400 as
      // authorization_pending; we additionally honour the three terminal
      // codes, which turns a 10-minute hang into an immediate diagnosis.
      const error = String(parseJsonObject(result.text)?.["error"] ?? "");
      if (error === "expired_token") {
        throw new AuthError("device-code-expired", "device code expired before authorization");
      }
      if (error === "access_denied") {
        throw new AuthError("access-denied", "authorization was denied in the browser");
      }
      if (error === "slow_down") {
        intervalS += SLOW_DOWN_INCREMENT_S;
      }
      await sleep(intervalS * 1000);
      continue;
    }

    if (result.status === 410) {
      throw new AuthError(
        "device-code-expired",
        "device code expired or was revoked before authorization",
      );
    }

    throw new AuthError(
      "server-error",
      `poll failed: HTTP ${result.status} ${result.text.slice(0, 200)}`,
    );
  }

  throw new AuthError("timeout", "user did not authorize within the device-code TTL");
}

/**
 * Rotate (access, refresh) if the access token is within `REFRESH_LEAD_S` of
 * expiry; otherwise return the input unchanged. On rotation the new pair is
 * persisted automatically.
 *
 * Rejects with `AuthError("unauthorized", ...)` when the server says the
 * refresh token is no longer valid (user revoked, rotation policy, …).
 */
export async function refreshIfNeeded(token: AuthToken): Promise<AuthToken> {
  // Env-injected credential — whatever issued it owns its lifetime.
  if (!token.refreshToken) return token;
  const expiresTs = token.expiresAt.getTime() / 1000;
  if (expiresTs - Date.now() / 1000 > REFRESH_LEAD_S) return token;

  let result: HttpResult;
  try {
    result = await postJson(
      `${apiBase()}/api/v1/sdk/auth/refresh`,
      { refresh_token: token.refreshToken },
      HTTP_TIMEOUT_S,
    );
  } catch (exc) {
    throw new AuthError("network-error", `could not reach refresh endpoint: ${excLabel(exc)}`);
  }

  if (result.status === 401) {
    throw new AuthError("unauthorized", "refresh token rejected by server");
  }
  if (result.status !== 200) {
    throw new AuthError(
      "server-error",
      `refresh failed: HTTP ${result.status} ${result.text.slice(0, 200)}`,
    );
  }
  const payload = parseJsonObject(result.text);
  if (payload === null) {
    throw new AuthError("malformed-response", "bad refresh payload: not a JSON object");
  }
  const refreshed = tokenFromResponse(payload);
  saveToken(refreshed);
  return refreshed;
}

/**
 * Revoke the server-side token + delete the local credentials file.
 *
 * Both operations are best-effort: a network failure during revoke does NOT
 * prevent the local file from being cleared. The user explicitly asked to log
 * out — leaving stale credentials on disk is worse than failing to notify the
 * server.
 */
export async function logout(token: AuthToken | null): Promise<void> {
  if (token !== null) {
    try {
      await postJson(`${apiBase()}/api/v1/sdk/auth/revoke`, { access_token: token.accessToken }, 5.0);
    } catch (exc) {
      logger.debug(`token revoke failed, clearing local credentials anyway: ${excLabel(exc)}`);
    }
  }
  deleteToken();
}
