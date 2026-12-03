/**
 * Limits below what Gjallar may send are warned about, never refused — the
 * port of tests/test_network_floors.py. The floors and the exact warning lines
 * come from the shared ../../tests/vectors/network_floors.json, so the lines
 * stay byte-identical across the two SDKs.
 */
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { GjallarAgent } from "../src/agent.js";
import { HarnessConfig } from "../src/harness/config.js";
import type { HarnessConfigInit } from "../src/harness/config.js";
import {
  NETWORK_FLOOR_BODY_BYTES,
  NETWORK_FLOOR_MESSAGE_BYTES,
  NETWORK_FLOOR_RATE_PER_MIN,
  networkFloorProblems,
} from "../src/harness/floors.js";
import { setGjallarLogLevel } from "../src/logger.js";
import { createGjallarApp } from "../src/server.js";

interface FloorCase {
  config: { rate_limit?: string | null; max_message_bytes?: number | null; max_body_bytes?: number | null };
  warnings: string[];
  why: string;
}

interface FloorVectors {
  rate_floor_per_min: number;
  message_floor_bytes: number;
  body_floor_bytes: number;
  cases: FloorCase[];
}

const VECTORS: FloorVectors = JSON.parse(
  readFileSync(new URL("../../tests/vectors/network_floors.json", import.meta.url), "utf-8"),
);
const PREFIX = "[gjallar] ";

/** The vector names HarnessConfig fields by their Python names. */
function configFrom(c: FloorCase["config"]): HarnessConfig {
  const init: HarnessConfigInit = {};
  if ("rate_limit" in c) init.rateLimit = c.rate_limit;
  if ("max_message_bytes" in c) init.maxMessageBytes = c.max_message_bytes;
  if ("max_body_bytes" in c) init.maxBodyBytes = c.max_body_bytes;
  return new HarnessConfig(init);
}

function agentWith(cfg: HarnessConfig | null): GjallarAgent {
  const agent = new GjallarAgent({ name: "Floors", capabilities: [{ id: "x", name: "X" }] });
  agent.harnessConfig = cfg;
  return agent;
}

let warn: ReturnType<typeof vi.spyOn>;

function floorLines(): string[] {
  return warn.mock.calls
    .map((args) => String(args[0]))
    .filter((line) => line.includes("Gjallar network floor"));
}

beforeEach(() => {
  setGjallarLogLevel("warning");
  warn = vi.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("network floors (shared vectors)", () => {
  it("uses the floors the vectors pin", () => {
    expect(NETWORK_FLOOR_RATE_PER_MIN).toBe(VECTORS.rate_floor_per_min);
    expect(NETWORK_FLOOR_MESSAGE_BYTES).toBe(VECTORS.message_floor_bytes);
    expect(NETWORK_FLOOR_BODY_BYTES).toBe(VECTORS.body_floor_bytes);
  });

  it.each(VECTORS.cases)("names the problems: $why", (c) => {
    const problems = networkFloorProblems(configFrom(c.config));
    expect(problems.map((p) => PREFIX + p)).toEqual(c.warnings);
  });

  it.each(VECTORS.cases)("the app factory logs each problem once and still builds: $why", (c) => {
    const app = createGjallarApp(agentWith(configFrom(c.config)));
    expect(typeof app.handler).toBe("function");
    expect(floorLines()).toEqual(c.warnings);
  });
});

describe("network floors", () => {
  it("prints no floor warning on the default limits", () => {
    createGjallarApp(agentWith(null));
    createGjallarApp(agentWith(new HarnessConfig()));
    expect(floorLines()).toEqual([]);
  });

  it("still serves with a low limit", async () => {
    const server = createGjallarApp(agentWith(new HarnessConfig({ rateLimit: "1/sec" }))).listen(
      0,
      "127.0.0.1",
    );
    try {
      await new Promise<void>((resolve) => server.once("listening", () => resolve()));
      const { port } = server.address() as { port: number };
      const res = await fetch(`http://127.0.0.1:${port}/.well-known/gjallar.json`);
      expect(res.status).toBe(200);
      expect(floorLines()).toHaveLength(1);
    } finally {
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});
