/**
 * The leveled `[gjallar]` logger must actually gate EVERY SDK log site.
 *
 * Regression: the harness signature gate, auto-recall, and the agent startup
 * lines used to call `console.*` directly, so `setGjallarLogLevel("error")`
 * silenced server.ts but left signature-gate warnings streaming one line per
 * request. Python routes all of them through `logging.getLogger("gjallar")`.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { HarnessConfig } from "../src/harness/config.js";
import { SignatureGate } from "../src/harness/signature.js";
import { logger, setGjallarLogLevel } from "../src/logger.js";

afterEach(() => {
  vi.restoreAllMocks();
  setGjallarLogLevel("warning"); // module default
});

describe("leveled logger", () => {
  it("gates each level", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const info = vi.spyOn(console, "log").mockImplementation(() => {});

    setGjallarLogLevel("error");
    logger.warning("hidden");
    logger.info("hidden");
    expect(warn).not.toHaveBeenCalled();
    expect(info).not.toHaveBeenCalled();

    setGjallarLogLevel("info");
    logger.warning("shown");
    logger.info("shown");
    expect(warn).toHaveBeenCalledTimes(1);
    expect(info).toHaveBeenCalledTimes(1);
  });

  it("normalizes 'warn' and falls back to info on unknown values", () => {
    const debug = vi.spyOn(console, "debug").mockImplementation(() => {});
    const info = vi.spyOn(console, "log").mockImplementation(() => {});

    setGjallarLogLevel("warn"); // alias for "warning"
    logger.info("hidden");
    expect(info).not.toHaveBeenCalled();

    // Python: getattr(logging, level.upper(), logging.INFO)
    setGjallarLogLevel("nonsense");
    logger.info("shown");
    logger.debug("hidden");
    expect(info).toHaveBeenCalledTimes(1);
    expect(debug).not.toHaveBeenCalled();
  });

  it("prefixes every line with [gjallar]", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    setGjallarLogLevel("warning");
    logger.warning("something");
    expect(warn).toHaveBeenCalledWith("[gjallar] something");
  });
});

describe("SDK log sites honor the level", () => {
  it("setGjallarLogLevel('error') silences the warn-mode signature banner", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    // public_url unset => signature_mode 'auto' resolves to warn, which logs a
    // one-time "signatures are NOT enforced" banner and then allows the call.
    const cfg = new HarnessConfig();
    const ctx = {
      message: "hi",
      ctx: { contextId: "s", taskId: "t" },
      clientIp: "1.2.3.4",
      gjallarMeta: {},
      requestId: "r1",
    };

    setGjallarLogLevel("error");
    await new SignatureGate(cfg).check(ctx);
    expect(warn).not.toHaveBeenCalled();

    setGjallarLogLevel("warning");
    await new SignatureGate(cfg).check(ctx);
    expect(warn).toHaveBeenCalled();
    expect(String(warn.mock.calls[0]?.[0])).toContain("NOT enforced");
  });
});
