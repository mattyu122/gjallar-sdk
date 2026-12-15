/**
 * For tests about what a handler may do on a verified call (read the history
 * callback, recall) and not about how the gate decides: the signature gate
 * vouches for every call, whatever it carries. The gate itself, with real
 * signed proofs, is exercised in historyCallback.test.ts and server.test.ts.
 */
import { vi } from "vitest";

import { SignatureGate } from "../src/harness/signature.js";

export function everyCallVerified(): void {
  vi.spyOn(SignatureGate.prototype, "checkShape").mockReturnValue(true);
  vi.spyOn(SignatureGate.prototype, "check").mockResolvedValue(true);
}
