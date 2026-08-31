/**
 * `gjallar login` / `gjallar logout` — CLI authentication.
 *
 * Port of `cmd_login` / `cmd_logout` in the Python SDK's `cli.py`. The flow is
 * RFC 8628 device-code against the Gjallar API (see `../auth.ts`): request a
 * device code, show the user a verification URI + user code, try to open a
 * browser, poll until authorized, persist the token at mode 0600.
 *
 * Both commands are self-contained: `cli.ts` only has to route argv here.
 */

import {
  AuthError,
  apiBase,
  deviceLogin as defaultDeviceLogin,
  loadToken as defaultLoadToken,
  logout as defaultLogout,
} from "../auth.js";
import type { AuthToken, DeviceLoginOptions } from "../auth.js";

// ---------------------------------------------------------------------------
// Terminal formatting — port of the Python SDK's `_term.py`
// ---------------------------------------------------------------------------

interface Palette {
  readonly green: string;
  readonly yellow: string;
  readonly red: string;
  readonly bold: string;
  readonly dim: string;
  readonly reset: string;
}

const NO_COLOR: Palette = {
  green: "",
  yellow: "",
  red: "",
  bold: "",
  dim: "",
  reset: "",
};

const ANSI: Palette = {
  green: "\u001b[32m",
  yellow: "\u001b[33m",
  red: "\u001b[31m",
  bold: "\u001b[1m",
  dim: "\u001b[2m",
  reset: "\u001b[0m",
};

/** Colors degrade to empty strings when stdout isn't a TTY, `NO_COLOR` is set,
 * or `TERM=dumb` — so piped output and CI logs stay free of escape garbage.
 * Resolved per call (not at import) so tests and `NO_COLOR` always win. */
function palette(): Palette {
  const useColor =
    process.stdout.isTTY === true &&
    process.env["NO_COLOR"] === undefined &&
    (process.env["TERM"] ?? "") !== "dumb";
  return useColor ? ANSI : NO_COLOR;
}

const ok = (msg: string): string => `  ${palette().green}✓${palette().reset} ${msg}`;
const warn = (msg: string): string => `  ${palette().yellow}⚠${palette().reset} ${msg}`;
const err = (msg: string): string => `  ${palette().red}✗${palette().reset} ${msg}`;

const stdoutPrint = (line = ""): void => {
  process.stdout.write(`${line}\n`);
};

// ---------------------------------------------------------------------------
// Injection seam
// ---------------------------------------------------------------------------

/**
 * The slice of `../auth.ts` these commands use. Injectable so the CLI surface
 * is testable without a network, a browser, or a real home directory.
 */
export interface AuthPort {
  deviceLogin(options: DeviceLoginOptions): Promise<AuthToken>;
  loadToken(): AuthToken | null;
  logout(token: AuthToken | null): Promise<void>;
  apiBase(): string;
}

const defaultAuth: AuthPort = {
  deviceLogin: defaultDeviceLogin,
  loadToken: defaultLoadToken,
  logout: defaultLogout,
  apiBase,
};

export interface LoginArgs {
  /** Overrides the `command_hint` reported to the server (default `gjallar login`). */
  commandHint?: string | null;
  auth?: AuthPort;
  print?: (line?: string) => void;
}

export interface LogoutArgs {
  auth?: AuthPort;
  print?: (line?: string) => void;
}

/**
 * When login fails with `network-error`, print the URL the SDK tried plus the
 * local-backend hint. Gives developers an actionable signal instead of a bare
 * `ECONNREFUSED`.
 *
 * The command shown is the Gjallar API's own (a Python service) — this is how
 * you boot the backend, regardless of which SDK you build agents with.
 */
function printNetworkErrorHint(print: (line?: string) => void, tried: string): void {
  const { dim, bold, reset } = palette();
  print(`     ${dim}tried: ${tried}${reset}`);
  // Two different failures wear the same ECONNREFUSED, and the fix for each is
  // the opposite of the other: a localhost target means the operator meant to
  // run the backend themselves and it is not up; the production default means
  // there is nothing local to boot.
  if (tried.includes("localhost") && !process.env["GJALLAR_API_BASE"]) {
    print(`     ${dim}is your local API running? from the gjallar-api repo:${reset}`);
    print(`     ${dim}  ${bold}uvicorn app.main:app --reload${reset}`);
  } else if (!process.env["GJALLAR_API_BASE"]) {
    print(`     ${dim}check your connection, or retry shortly — this is the hosted API.${reset}`);
    print(
      `     ${dim}running the backend yourself? ${bold}GJALLAR_ENV=development${reset}` +
        `${dim} points here at localhost:8000.${reset}`,
    );
  }
}

/** Run the device-code login flow and persist the issued token. */
export async function cmdLogin(args: LoginArgs = {}): Promise<number> {
  const auth = args.auth ?? defaultAuth;
  const print = args.print ?? stdoutPrint;
  const { bold, reset } = palette();

  let token: AuthToken;
  try {
    token = await auth.deviceLogin({
      commandHint: args.commandHint ?? "gjallar login",
      print,
    });
  } catch (exc) {
    if (exc instanceof AuthError) {
      const suffix = exc.detail ? `: ${exc.detail}` : "";
      print(err(`login failed: ${exc.reason}${suffix}`));
      if (exc.reason === "network-error") printNetworkErrorHint(print, auth.apiBase());
      return 1;
    }
    print(err(`login failed: ${exc instanceof Error ? exc.message : String(exc)}`));
    return 1;
  }

  print();
  const who = token.email || token.accountId;
  print(ok(`signed in as ${bold}${who}${reset}`));
  return 0;
}

/** Revoke the local token + clear `~/.config/gjallar/credentials.json`. */
export async function cmdLogout(args: LogoutArgs = {}): Promise<number> {
  const auth = args.auth ?? defaultAuth;
  const print = args.print ?? stdoutPrint;

  const token = auth.loadToken();
  if (token === null) {
    print(warn("not signed in; nothing to revoke."));
    return 0;
  }
  await auth.logout(token);
  print(ok("logged out (token revoked, local credentials cleared)."));
  return 0;
}
