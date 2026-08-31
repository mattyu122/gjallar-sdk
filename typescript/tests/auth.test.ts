/**
 * Tests for `src/auth.ts` (device-code flow + credential storage) and
 * `src/commands/login.ts` (`gjallar login` / `gjallar logout`).
 *
 * Hermetic: `XDG_CONFIG_HOME` is pointed at a fresh tmp dir for every test, so
 * the real `~/.config/gjallar/credentials.json` is never read or written, and
 * `fetch` is always stubbed — nothing here touches the network or a browser.
 */

import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  AuthError,
  apiBase,
  credentialsDir,
  credentialsPath,
  deleteToken,
  deviceLogin,
  loadToken,
  logout,
  openBrowser,
  refreshIfNeeded,
  saveToken,
  withCodeQuery,
} from "../src/auth.js";
import type { AuthToken, DeviceLoginOptions } from "../src/auth.js";
import { cmdLogin, cmdLogout } from "../src/commands/login.js";
import type { AuthPort } from "../src/commands/login.js";

// This file tests the credentials FILE. The suite-wide setup signs every
// test in via GJALLAR_API_TOKEN, which would shadow the file entirely.
beforeEach(() => {
  delete process.env["GJALLAR_API_TOKEN"];
});

// --- harness -----------------------------------------------------------------

let configHome: string;

beforeEach(() => {
  configHome = mkdtempSync(join(tmpdir(), "gjallar-auth-"));
  vi.stubEnv("XDG_CONFIG_HOME", configHome);
  vi.stubEnv("GJALLAR_API_BASE", "http://api.test");
  vi.stubEnv("GJALLAR_NO_BROWSER", "1");
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  rmSync(configHome, { recursive: true, force: true });
});

const POSIX = process.platform !== "win32";

const stripAnsi = (s: string): string => s.replace(/\u001b\[[0-9;]*m/g, "");

const modeOf = (path: string): number => statSync(path).mode & 0o777;

/** Minimal `Response` stand-in — `auth.ts` only reads `.status` / `.text()`. */
const resp = (status: number, body: unknown = {}): Response =>
  ({
    status,
    text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
  }) as unknown as Response;

interface FetchCall {
  readonly url: string;
  readonly body: Record<string, unknown>;
}

/** Stub `fetch` with a scripted queue of responses; records every call. */
function stubFetch(script: ReadonlyArray<Response | Error>): FetchCall[] {
  const calls: FetchCall[] = [];
  let i = 0;
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    calls.push({ url: String(url), body: JSON.parse(String(init.body)) as Record<string, unknown> });
    const next = script[Math.min(i, script.length - 1)];
    i += 1;
    if (next instanceof Error) throw next;
    return next as Response;
  });
  return calls;
}

const tokenPayload = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  access_token: "at-secret-value",
  refresh_token: "rt-secret-value",
  expires_at: "2099-01-01T00:00:00+00:00",
  account_id: "acct-1",
  email: "dev@example.com",
  ...overrides,
});

const aToken = (overrides: Partial<AuthToken> = {}): AuthToken => ({
  accessToken: "at-secret-value",
  refreshToken: "rt-secret-value",
  expiresAt: new Date("2099-01-01T00:00:00Z"),
  accountId: "acct-1",
  email: "dev@example.com",
  ...overrides,
});

/** Collect the lines a command/flow prints. */
function recorder(): { print: (line?: string) => void; text: () => string } {
  const lines: string[] = [];
  return {
    print: (line = "") => {
      lines.push(line);
    },
    text: () => stripAnsi(lines.join("\n")),
  };
}

const noBrowser = async (): Promise<boolean> => false;
const noSleep = async (): Promise<void> => undefined;

const loginOpts = (extra: DeviceLoginOptions = {}): DeviceLoginOptions => ({
  openBrowser: noBrowser,
  sleep: noSleep,
  ...extra,
});

// --- API base ----------------------------------------------------------------

describe("apiBase", () => {
  it("defaults to production like the Python SDK", () => {
    // 0.20.0: everyone who installs from npm hits this path and almost none
    // of them run a Gjallar backend locally. Anti-regression — do not make
    // localhost the default again.
    vi.stubEnv("GJALLAR_API_BASE", "");
    vi.stubEnv("GJALLAR_ENV", "");
    expect(apiBase()).toBe("https://api.gjallarai.com");
  });

  it("honors GJALLAR_ENV=development as the localhost opt-in", () => {
    vi.stubEnv("GJALLAR_API_BASE", "");
    vi.stubEnv("GJALLAR_ENV", "DEVELOPMENT");
    expect(apiBase()).toBe("http://localhost:8000");
  });

  it("sends GJALLAR_ENV=production and typos to production", () => {
    // Only the word `development` may select localhost. A typo landing on
    // production fails visibly; landing on localhost fails invisibly.
    vi.stubEnv("GJALLAR_API_BASE", "");
    for (const value of ["production", "dev", "develop", "staging"]) {
      vi.stubEnv("GJALLAR_ENV", value);
      expect(apiBase()).toBe("https://api.gjallarai.com");
    }
  });

  it("lets GJALLAR_API_BASE win and strips trailing slashes", () => {
    vi.stubEnv("GJALLAR_ENV", "development");
    vi.stubEnv("GJALLAR_API_BASE", "https://staging.example.com//");
    expect(apiBase()).toBe("https://staging.example.com");
  });
});

// --- credential storage ------------------------------------------------------

describe("credential storage", () => {
  it("puts credentials under $XDG_CONFIG_HOME/gjallar", () => {
    expect(credentialsDir()).toBe(join(configHome, "gjallar"));
    expect(credentialsPath()).toBe(join(configHome, "gjallar", "credentials.json"));
  });

  it("writes the Python-compatible JSON shape", () => {
    saveToken(aToken());
    const raw = JSON.parse(readFileSync(credentialsPath(), "utf-8")) as Record<string, unknown>;
    expect(raw).toEqual({
      access_token: "at-secret-value",
      refresh_token: "rt-secret-value",
      expires_at: "2099-01-01T00:00:00.000+00:00",
      account_id: "acct-1",
      email: "dev@example.com",
    });
  });

  it.runIf(POSIX)("creates the directory 0700 and the file 0600", () => {
    saveToken(aToken());
    expect(modeOf(credentialsDir())).toBe(0o700);
    expect(modeOf(credentialsPath())).toBe(0o600);
  });

  it.runIf(POSIX)("tightens a world-readable leftover tmp file", () => {
    mkdirSync(credentialsDir(), { recursive: true });
    const tmp = `${credentialsPath()}.tmp`;
    writeFileSync(tmp, "stale");
    chmodSync(tmp, 0o644);
    saveToken(aToken());
    expect(modeOf(credentialsPath())).toBe(0o600);
    expect(existsSync(tmp)).toBe(false);
  });

  it("round-trips through loadToken", () => {
    saveToken(aToken());
    const loaded = loadToken();
    expect(loaded?.accessToken).toBe("at-secret-value");
    expect(loaded?.refreshToken).toBe("rt-secret-value");
    expect(loaded?.accountId).toBe("acct-1");
    expect(loaded?.email).toBe("dev@example.com");
    expect(loaded?.expiresAt.toISOString()).toBe("2099-01-01T00:00:00.000Z");
  });

  it("reads a file written by the Python SDK", () => {
    mkdirSync(credentialsDir(), { recursive: true });
    writeFileSync(
      credentialsPath(),
      JSON.stringify({
        access_token: "at",
        refresh_token: "rt",
        expires_at: "2099-06-01T12:30:00+00:00",
        account_id: "acct-py",
        email: null,
      }),
    );
    const loaded = loadToken();
    expect(loaded?.accountId).toBe("acct-py");
    expect(loaded?.email).toBeNull();
    expect(loaded?.expiresAt.toISOString()).toBe("2099-06-01T12:30:00.000Z");
  });

  it("returns null for absent / malformed / incomplete credentials", () => {
    expect(loadToken()).toBeNull();

    mkdirSync(credentialsDir(), { recursive: true });
    writeFileSync(credentialsPath(), "{not json");
    expect(loadToken()).toBeNull();

    writeFileSync(credentialsPath(), JSON.stringify({ access_token: "at" }));
    expect(loadToken()).toBeNull();

    writeFileSync(
      credentialsPath(),
      JSON.stringify({ ...tokenPayload(), expires_at: "not-a-date" }),
    );
    expect(loadToken()).toBeNull();
  });

  it("deleteToken removes the file and is a no-op when absent", () => {
    saveToken(aToken());
    deleteToken();
    expect(existsSync(credentialsPath())).toBe(false);
    expect(() => deleteToken()).not.toThrow();
  });
});

// --- URL + browser helpers ---------------------------------------------------

describe("withCodeQuery", () => {
  it("appends the user code, preserving an existing query string", () => {
    expect(withCodeQuery("https://app.test/cli-auth", "AB CD")).toBe(
      "https://app.test/cli-auth?code=AB%20CD",
    );
    expect(withCodeQuery("https://app.test/cli-auth?t=1", "ABCD")).toBe(
      "https://app.test/cli-auth?t=1&code=ABCD",
    );
  });
});

describe("openBrowser", () => {
  it("refuses non-http(s) URLs without spawning anything", async () => {
    vi.stubEnv("GJALLAR_NO_BROWSER", "");
    await expect(openBrowser("file:///etc/passwd")).resolves.toBe(false);
    await expect(openBrowser("not a url")).resolves.toBe(false);
  });

  it("honors GJALLAR_NO_BROWSER", async () => {
    await expect(openBrowser("https://app.test/cli-auth")).resolves.toBe(false);
  });
});

// --- device login ------------------------------------------------------------

const deviceOk = (overrides: Record<string, unknown> = {}): Response =>
  resp(200, {
    device_code: "dev-code-1",
    user_code: "WXYZ-1234",
    verification_uri: "https://app.test/cli-auth",
    expires_in_s: 600,
    ...overrides,
  });

describe("deviceLogin", () => {
  it("prints instructions, polls past a pending 400, and persists the token", async () => {
    const calls = stubFetch([deviceOk(), resp(400, { error: "authorization_pending" }), resp(200, tokenPayload())]);
    const out = recorder();
    const opened: string[] = [];

    const token = await deviceLogin(
      loginOpts({
        print: out.print,
        openBrowser: async (url: string) => {
          opened.push(url);
          return true;
        },
        commandHint: "gjallar login",
        hostHint: "test-host",
      }),
    );

    expect(token.accessToken).toBe("at-secret-value");
    expect(token.email).toBe("dev@example.com");

    // 1. device authorization request carries the hints Python sends
    expect(calls[0]?.url).toBe("http://api.test/api/v1/sdk/auth/device");
    expect(calls[0]?.body).toEqual({
      host_hint: "test-host",
      command_hint: "gjallar login",
      framework_hint: null,
    });
    // 2. + 3. poll the token endpoint with the device code
    expect(calls[1]?.url).toBe("http://api.test/api/v1/sdk/auth/token");
    expect(calls[1]?.body).toEqual({ device_code: "dev-code-1" });
    expect(calls).toHaveLength(3);

    // user-facing script
    const text = out.text();
    expect(text).toContain("Visit: https://app.test/cli-auth");
    expect(text).toContain("Enter the code: WXYZ-1234");
    expect(text).toContain("expires in ~10 minutes");
    expect(text).toContain("Opened your browser at the login page.");
    expect(text).toContain("Waiting for authorization...");
    // the browser gets the pre-filled URL
    expect(opened).toEqual(["https://app.test/cli-auth?code=WXYZ-1234"]);

    // secrets never reach the terminal
    expect(text).not.toContain("at-secret-value");
    expect(text).not.toContain("rt-secret-value");

    // and the token landed on disk, owner-only
    expect(loadToken()?.accessToken).toBe("at-secret-value");
    if (POSIX) expect(modeOf(credentialsPath())).toBe(0o600);
  });

  it("backs off 5s on RFC 8628 slow_down and keeps the server's interval", async () => {
    stubFetch([deviceOk({ interval: 3 }), resp(400, { error: "slow_down" }), resp(400, {}), resp(200, tokenPayload())]);
    const waits: number[] = [];

    await deviceLogin(
      loginOpts({
        print: () => undefined,
        sleep: async (ms: number) => {
          waits.push(ms);
        },
      }),
    );

    expect(waits).toEqual([8000, 8000]);
  });

  it("keeps polling through a transient network blip", async () => {
    let i = 0;
    const script: Array<Response | Error> = [
      deviceOk(),
      new TypeError("fetch failed"),
      resp(200, tokenPayload()),
    ];
    vi.stubGlobal("fetch", async () => {
      const next = script[i] as Response | Error;
      i += 1;
      if (next instanceof Error) throw next;
      return next;
    });

    const token = await deviceLogin(loginOpts({ print: () => undefined }));
    expect(token.accountId).toBe("acct-1");
    expect(i).toBe(3);
  });

  it.each([
    [resp(410, "gone"), "device-code-expired"],
    [resp(400, { error: "expired_token" }), "device-code-expired"],
    [resp(400, { error: "access_denied" }), "access-denied"],
    [resp(503, "upstream down"), "server-error"],
  ])("surfaces terminal poll outcomes as AuthError", async (pollResponse, reason) => {
    stubFetch([deviceOk(), pollResponse]);
    await expect(deviceLogin(loginOpts({ print: () => undefined }))).rejects.toMatchObject({
      name: "AuthError",
      reason,
    });
  });

  it("raises timeout when the TTL elapses without authorization", async () => {
    stubFetch([deviceOk(), resp(400, {})]);
    // deadline is computed from the first performance.now(); the second call
    // (the loop condition) lands past it.
    const now = vi.spyOn(performance, "now");
    now.mockReturnValueOnce(0).mockReturnValue(10_000_000);

    await expect(deviceLogin(loginOpts({ print: () => undefined }))).rejects.toMatchObject({
      reason: "timeout",
    });
  });

  it("maps a device-request failure to server-error / network-error / malformed-response", async () => {
    stubFetch([resp(500, "boom")]);
    await expect(deviceLogin(loginOpts({ print: () => undefined }))).rejects.toMatchObject({
      reason: "server-error",
    });

    stubFetch([new TypeError("fetch failed")]);
    await expect(deviceLogin(loginOpts({ print: () => undefined }))).rejects.toMatchObject({
      reason: "network-error",
    });

    stubFetch([resp(200, { user_code: "ABCD" })]);
    await expect(deviceLogin(loginOpts({ print: () => undefined }))).rejects.toMatchObject({
      reason: "malformed-response",
    });
  });

  it("rejects a token payload missing required fields", async () => {
    stubFetch([deviceOk(), resp(200, { access_token: "at", expires_at: "2099-01-01T00:00:00Z" })]);
    await expect(deviceLogin(loginOpts({ print: () => undefined }))).rejects.toMatchObject({
      reason: "malformed-response",
    });
    expect(existsSync(credentialsPath())).toBe(false);
  });
});

// --- refresh -----------------------------------------------------------------

describe("refreshIfNeeded", () => {
  it("returns the token untouched when expiry is far away", async () => {
    const calls = stubFetch([resp(200, tokenPayload())]);
    const token = aToken();
    await expect(refreshIfNeeded(token)).resolves.toBe(token);
    expect(calls).toHaveLength(0);
  });

  it("rotates and persists when inside the refresh lead", async () => {
    const soon = new Date(Date.now() + 60_000);
    const calls = stubFetch([
      resp(200, tokenPayload({ access_token: "at-2", refresh_token: "rt-2" })),
    ]);

    const rotated = await refreshIfNeeded(aToken({ expiresAt: soon }));

    expect(calls[0]?.url).toBe("http://api.test/api/v1/sdk/auth/refresh");
    expect(calls[0]?.body).toEqual({ refresh_token: "rt-secret-value" });
    expect(rotated.accessToken).toBe("at-2");
    expect(loadToken()?.accessToken).toBe("at-2");
  });

  it.each([
    [401, "unauthorized"],
    [500, "server-error"],
  ])("maps HTTP %i to reason %s", async (status, reason) => {
    stubFetch([resp(status, "nope")]);
    await expect(refreshIfNeeded(aToken({ expiresAt: new Date(Date.now() + 1000) }))).rejects.toMatchObject({
      reason,
    });
  });

  it("maps a transport failure to network-error", async () => {
    stubFetch([new TypeError("fetch failed")]);
    await expect(refreshIfNeeded(aToken({ expiresAt: new Date(Date.now() + 1000) }))).rejects.toMatchObject({
      reason: "network-error",
    });
  });
});

// --- logout ------------------------------------------------------------------

describe("logout", () => {
  it("revokes server-side and clears the local file", async () => {
    saveToken(aToken());
    const calls = stubFetch([resp(200, {})]);

    await logout(aToken());

    expect(calls[0]?.url).toBe("http://api.test/api/v1/sdk/auth/revoke");
    expect(calls[0]?.body).toEqual({ access_token: "at-secret-value" });
    expect(existsSync(credentialsPath())).toBe(false);
  });

  it("still clears the local file when revoke fails", async () => {
    saveToken(aToken());
    stubFetch([new TypeError("fetch failed")]);

    await logout(aToken());

    expect(existsSync(credentialsPath())).toBe(false);
  });

  it("skips the revoke call when there is no token", async () => {
    const calls = stubFetch([resp(200, {})]);
    await logout(null);
    expect(calls).toHaveLength(0);
  });
});

// --- gjallar login / logout commands -----------------------------------------

function fakeAuth(overrides: Partial<AuthPort> = {}): AuthPort {
  return {
    deviceLogin: async () => aToken(),
    loadToken: () => null,
    logout: async () => undefined,
    apiBase: () => "http://localhost:8000",
    ...overrides,
  };
}

describe("cmdLogin", () => {
  it("exits 0 and reports the signed-in identity", async () => {
    const out = recorder();
    const seen: DeviceLoginOptions[] = [];
    const rc = await cmdLogin({
      print: out.print,
      auth: fakeAuth({
        deviceLogin: async (options) => {
          seen.push(options);
          return aToken();
        },
      }),
    });

    expect(rc).toBe(0);
    expect(out.text()).toContain("✓ signed in as dev@example.com");
    expect(seen[0]?.commandHint).toBe("gjallar login");
  });

  it("falls back to the account id when the token has no email", async () => {
    const out = recorder();
    const rc = await cmdLogin({
      print: out.print,
      auth: fakeAuth({ deviceLogin: async () => aToken({ email: null }) }),
    });
    expect(rc).toBe(0);
    expect(out.text()).toContain("signed in as acct-1");
  });

  it("exits 1 and prints reason + detail on AuthError", async () => {
    const out = recorder();
    const rc = await cmdLogin({
      print: out.print,
      auth: fakeAuth({
        deviceLogin: async () => {
          throw new AuthError("device-code-expired", "device code expired");
        },
      }),
    });

    expect(rc).toBe(1);
    expect(out.text()).toContain("✗ login failed: device-code-expired: device code expired");
  });

  it("adds the local-backend hint on network-error against localhost", async () => {
    vi.stubEnv("GJALLAR_API_BASE", "");
    const out = recorder();
    const rc = await cmdLogin({
      print: out.print,
      auth: fakeAuth({
        deviceLogin: async () => {
          throw new AuthError("network-error", "could not reach Gjallar");
        },
      }),
    });

    expect(rc).toBe(1);
    const text = out.text();
    expect(text).toContain("tried: http://localhost:8000");
    expect(text).toContain("uvicorn app.main:app --reload");
  });

  it("does not print the local-backend hint for a remote API base", async () => {
    const out = recorder();
    await cmdLogin({
      print: out.print,
      auth: fakeAuth({
        apiBase: () => "https://api.gjallarai.com",
        deviceLogin: async () => {
          throw new AuthError("network-error", "dns failure");
        },
      }),
    });
    expect(out.text()).toContain("tried: https://api.gjallarai.com");
    expect(out.text()).not.toContain("uvicorn");
  });

  it("survives a non-AuthError failure", async () => {
    const out = recorder();
    const rc = await cmdLogin({
      print: out.print,
      auth: fakeAuth({
        deviceLogin: async () => {
          throw new Error("EACCES: permission denied");
        },
      }),
    });
    expect(rc).toBe(1);
    expect(out.text()).toContain("login failed: EACCES: permission denied");
  });
});

describe("cmdLogout", () => {
  it("says nothing to revoke when signed out", async () => {
    const out = recorder();
    const revoked: Array<AuthToken | null> = [];
    const rc = await cmdLogout({
      print: out.print,
      auth: fakeAuth({
        logout: async (t) => {
          revoked.push(t);
        },
      }),
    });

    expect(rc).toBe(0);
    expect(out.text()).toContain("⚠ not signed in; nothing to revoke.");
    expect(revoked).toHaveLength(0);
  });

  it("revokes the saved token end-to-end through the real auth module", async () => {
    saveToken(aToken());
    const calls = stubFetch([resp(200, {})]);
    const out = recorder();

    const rc = await cmdLogout({ print: out.print });

    expect(rc).toBe(0);
    expect(calls[0]?.url).toBe("http://api.test/api/v1/sdk/auth/revoke");
    expect(calls[0]?.body).toEqual({ access_token: "at-secret-value" });
    expect(existsSync(credentialsPath())).toBe(false);
    expect(out.text()).toContain("✓ logged out (token revoked, local credentials cleared).");
  });
});
