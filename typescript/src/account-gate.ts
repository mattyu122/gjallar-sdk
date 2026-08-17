/**
 * Account gate for the commands that are not free to run.
 *
 * `gjallar init` scaffolds an empty project and stays open. Everything past
 * that — `wrap`, `verify`, `publish` — needs an account, so the toolchain has
 * one answer rather than a per-flag mix of open and closed.
 *
 * Nothing here is a technical necessity: `wrap` writes a local file and
 * `verify` talks to the agent you are running. The gate is a product decision
 * about who may use the toolchain, and it has two consequences worth stating
 * plainly rather than discovering: these commands cannot run fully offline, and
 * CI must supply `GJALLAR_API_TOKEN`, because no pipeline can complete a
 * device-code browser handshake.
 *
 * Port of `_ensure_login` in the Python CLI; keep the two in step.
 */

import { loadToken, refreshIfNeeded, deviceLogin, deleteToken, TOKEN_ENV, AuthError } from "./auth.js";
import { print } from "./cli-shared.js";

/**
 * Resolve credentials for `commandHint`, logging in interactively if needed.
 *
 * Returns true when the caller may proceed. A transient refresh failure also
 * returns true: the saved access token may well still be good, and the request
 * that follows is a better judge than we are.
 */
export async function ensureLogin(commandHint: string): Promise<boolean> {
  const stored = loadToken();
  if (stored !== null) {
    try {
      await refreshIfNeeded(stored);
      return true;
    } catch (exc) {
      const reason = exc instanceof AuthError ? exc.reason : "unknown";
      if (reason === "unauthorized") {
        print("  ! your saved login is no longer valid — re-authenticating.");
        deleteToken();
      } else {
        print(`  ! couldn't refresh auth token (${reason}).`);
        return true;
      }
    }
  }

  // Never start a browser handshake nobody can complete. Without this a
  // pipeline, a container, or a test runner blocks on device-code polling
  // until it times out, and the operator sees a hang instead of the one line
  // that would fix it.
  if (process.stdin.isTTY !== true) {
    print();
    print(`  ✗ \`${commandHint}\` needs an account, and this is not an interactive terminal.`);
    print(`     set ${TOKEN_ENV}, or run \`gjallar login\` on a machine with a browser.`);
    return false;
  }

  print();
  print(`  → \`${commandHint}\` needs you to log in.`);
  print("     One-time browser handshake — future runs reuse the saved token.");
  print(`     No browser (CI, container)? Set ${TOKEN_ENV} instead.`);
  try {
    const token = await deviceLogin({ commandHint });
    print();
    print(`  ✓ signed in as ${token.email ?? token.accountId}`);
    print();
    return true;
  } catch (exc) {
    const reason = exc instanceof AuthError ? exc.reason : "unknown";
    print(`  ✗ login failed: ${reason}`);
    return false;
  }
}
