/**
 * Hermetic auth for every test in this package.
 *
 * Two problems this solves, both of which produced a green suite that lied:
 *
 *  1. `loadToken()` reads `$XDG_CONFIG_HOME/gjallar/credentials.json`. Without
 *     pinning that, the suite reads the developer's REAL credentials — so
 *     account-gated commands passed on a logged-in laptop and failed on a clean
 *     machine and in CI. Same class of bug as the Python `conftest.py` telemetry
 *     isolation.
 *
 *  2. `wrap` / `verify` / `publish` are account-gated, but nearly every test is
 *     about what those commands DO, not who may run them. Setting the CI
 *     credential signs the whole suite in the same way a pipeline would — no
 *     module mocking, and it exercises the real `loadToken` path.
 *
 * Tests about the gate itself delete `GJALLAR_API_TOKEN` for their own scope.
 *
 * `GJALLAR_PUBLIC_URL` is cleared for the same reason: `buildAgent()` reads it
 * when no `publicUrl` is passed, which flips the signature gate to strict — so
 * a developer who exports it in their shell would see unsigned test calls
 * 401 across the suite. Tests that want it set stub it for their own scope.
 */

import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach } from "vitest";

const HERMETIC_CONFIG_HOME = mkdtempSync(join(tmpdir(), "gjallar-test-xdg-"));

beforeEach(() => {
  process.env["XDG_CONFIG_HOME"] = HERMETIC_CONFIG_HOME;
  process.env["GJALLAR_API_TOKEN"] = "test-ci-token";
  delete process.env["GJALLAR_PUBLIC_URL"];
});
