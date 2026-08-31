/**
 * `gjallar wrap` tests — framework detection, adapter rendering, and the
 * command's write/refuse decisions.
 *
 * Mirrors the assertions of the Python suite (`../tests/test_wrap_detection.py`
 * and the wrap half of `../tests/test_cli.py`) against the JS-ecosystem port:
 * deps-and-imports detection, workspace refusal, ambiguity refusal, the
 * TODO-anchored import block, and the wrap → verify → publish banner.
 *
 * Hermetic: every case runs inside a fresh `os.tmpdir()` directory. Nothing
 * touches the real HOME, the user's project, or the network.
 */

import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  SUPPORTED_FRAMEWORKS,
  isSupportedFramework,
  renderAdapter,
  slugify,
} from "../src/adapters.js";
import type { FrameworkId } from "../src/adapters.js";
import { cmdWrap } from "../src/commands/wrap.js";
import {
  detectFrameworks,
  detectWorkspaceSubprojects,
  inspectProject,
} from "../src/wrap-detection.js";

// --- tmp project scaffolding -------------------------------------------------

let roots: string[] = [];

/** Create a throwaway project directory from a `{relativePath: contents}` map. */
function makeProject(files: Record<string, string | object>): string {
  const root = mkdtempSync(join(tmpdir(), "gjallar-wrap-"));
  roots.push(root);
  for (const [rel, body] of Object.entries(files)) {
    const path = join(root, rel);
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, typeof body === "string" ? body : JSON.stringify(body, null, 2));
  }
  return root;
}

// --- output capture ----------------------------------------------------------

let stdoutLines: string[];
const output = (): string => stdoutLines.join("");

beforeEach(() => {
  stdoutLines = [];
  vi.spyOn(process.stdout, "write").mockImplementation(((chunk: unknown) => {
    stdoutLines.push(String(chunk));
    return true;
  }) as typeof process.stdout.write);
});

afterEach(() => {
  vi.restoreAllMocks();
  for (const root of roots) rmSync(root, { recursive: true, force: true });
  roots = [];
});

// ===========================================================================
// detectFrameworks
// ===========================================================================

describe("detectFrameworks", () => {
  const DEP_CASES: ReadonlyArray<[string, string]> = [
    ["@mastra/core", "mastra"],
    ["@langchain/langgraph", "langgraph"],
    ["langchain", "langchain"],
    ["@openai/agents", "openai-agents"],
    ["@anthropic-ai/claude-agent-sdk", "claude-agent-sdk"],
    ["ai", "vercel-ai"],
    ["@ai-sdk/openai", "vercel-ai"],
  ];

  it.each(DEP_CASES)("detects %s as %s from dependencies", (dep, framework) => {
    const root = makeProject({ "package.json": { dependencies: { [dep]: "^1.0.0" } } });
    expect(detectFrameworks(root)).toEqual([framework]);
  });

  it("counts devDependencies too", () => {
    const root = makeProject({ "package.json": { devDependencies: { "@mastra/core": "^1" } } });
    expect(detectFrameworks(root)).toEqual(["mastra"]);
  });

  it("detects from source imports when nothing is declared", () => {
    const root = makeProject({
      "package.json": { name: "x" },
      "src/agent.ts": 'import { Agent } from "@mastra/core/agent";\nexport const a = new Agent();\n',
    });
    expect(detectFrameworks(root)).toEqual(["mastra"]);
  });

  it("detects require() and dynamic import() call forms", () => {
    const root = makeProject({
      "package.json": { name: "x" },
      "index.cjs": 'const { run } = require("@openai/agents");\n',
    });
    expect(detectFrameworks(root)).toEqual(["openai-agents"]);
  });

  it("ignores commented-out imports", () => {
    const root = makeProject({
      "package.json": { name: "x" },
      "index.js": '// import { Agent } from "@mastra/core";\n * from "@openai/agents"\n',
    });
    expect(detectFrameworks(root)).toEqual([]);
  });

  it("never reads vendored dependencies", () => {
    const root = makeProject({
      "package.json": { name: "x" },
      "node_modules/some-lib/package.json": { dependencies: { "@mastra/core": "^1" } },
      "node_modules/some-lib/index.js": 'import "@openai/agents";',
    });
    expect(detectFrameworks(root)).toEqual([]);
  });

  it("finds a nested manifest in a monorepo", () => {
    const root = makeProject({
      "package.json": { name: "root" },
      "apps/agent/package.json": { dependencies: { "@langchain/langgraph": "^0.2" } },
    });
    expect(detectFrameworks(root)).toEqual(["langgraph"]);
  });

  it("suppresses langchain when langgraph is present (langgraph is the specific signal)", () => {
    const root = makeProject({
      "package.json": {
        dependencies: { "@langchain/langgraph": "^0.2", "@langchain/core": "^0.3" },
      },
    });
    expect(detectFrameworks(root)).toEqual(["langgraph"]);
  });

  it("suppresses vercel-ai when mastra is present (mastra configures ai-sdk models)", () => {
    const root = makeProject({
      "package.json": { dependencies: { "@mastra/core": "^1", "@ai-sdk/openai": "^1" } },
    });
    expect(detectFrameworks(root)).toEqual(["mastra"]);
  });

  it("reports genuinely blended projects in detector-priority order", () => {
    const root = makeProject({
      "package.json": {
        dependencies: { "@openai/agents": "^0.1", "@langchain/langgraph": "^0.2" },
      },
    });
    expect(detectFrameworks(root)).toEqual(["langgraph", "openai-agents"]);
  });

  it("returns an empty list when nothing matches", () => {
    const root = makeProject({ "package.json": { dependencies: { express: "^4" } } });
    expect(detectFrameworks(root)).toEqual([]);
  });

  it("survives a malformed package.json", () => {
    const root = makeProject({ "package.json": "{ not json at all" });
    expect(detectFrameworks(root)).toEqual([]);
  });

  it("survives a missing directory", () => {
    expect(detectFrameworks(join(tmpdir(), "gjallar-wrap-does-not-exist-xyz"))).toEqual([]);
  });
});

// ===========================================================================
// detectWorkspaceSubprojects
// ===========================================================================

describe("detectWorkspaceSubprojects", () => {
  it("lists agent-shaped children with their frameworks", () => {
    const root = makeProject({
      "voyager/package.json": { dependencies: { "@mastra/core": "^1" } },
      "hermes/package.json": { dependencies: { "@openai/agents": "^0.1" } },
      "scripts/deploy.sh": "#!/bin/sh\n",
      "node_modules/pkg/package.json": { name: "pkg" },
      ".github/workflows/ci.yml": "on: push\n",
    });
    expect(detectWorkspaceSubprojects(root)).toEqual([
      { name: "hermes", frameworks: ["openai-agents"] },
      { name: "voyager", frameworks: ["mastra"] },
    ]);
  });

  it("reports an undetectable subproject with an empty framework list", () => {
    const root = makeProject({ "solo/index.js": "module.exports = {};\n" });
    expect(detectWorkspaceSubprojects(root)).toEqual([{ name: "solo", frameworks: [] }]);
  });

  it("returns nothing for a flat project", () => {
    const root = makeProject({ "package.json": { name: "x" }, "index.js": "" });
    expect(detectWorkspaceSubprojects(root)).toEqual([]);
  });
});

// ===========================================================================
// inspectProject
// ===========================================================================

describe("inspectProject", () => {
  it("reads an ESM JavaScript project", () => {
    const root = makeProject({
      "package.json": { name: "@acme/support-agent", description: "Helps", type: "module" },
      "package-lock.json": "{}",
    });
    const p = inspectProject(root);
    expect(p.lang).toBe("js");
    expect(p.moduleKind).toBe("esm");
    expect(p.ext).toBe(".js");
    expect(p.packageManager).toBe("npm");
    expect(p.packageName).toBe("@acme/support-agent");
    expect(p.packageDescription).toBe("Helps");
    expect(p.hasSdkDep).toBe(false);
  });

  it("emits .mjs for a CommonJS project (ESM templates must load)", () => {
    const root = makeProject({ "package.json": { name: "x" } });
    const p = inspectProject(root);
    expect(p.moduleKind).toBe("cjs");
    expect(p.ext).toBe(".mjs");
  });

  it("emits .ts for a TypeScript project", () => {
    const root = makeProject({ "package.json": { name: "x" }, "tsconfig.json": "{}" });
    expect(inspectProject(root).ext).toBe(".ts");
  });

  it("picks the package manager from the lockfile", () => {
    const root = makeProject({ "package.json": { name: "x" }, "pnpm-lock.yaml": "" });
    expect(inspectProject(root).packageManager).toBe("pnpm");
  });

  it("prefers an explicit packageManager field", () => {
    const root = makeProject({
      "package.json": { name: "x", packageManager: "yarn@4.1.0" },
      "package-lock.json": "{}",
    });
    expect(inspectProject(root).packageManager).toBe("yarn");
  });

  it("notices an already-declared SDK dependency", () => {
    const root = makeProject({ "package.json": { dependencies: { "gjallar-sdk": "^0.16.1" } } });
    expect(inspectProject(root).hasSdkDep).toBe(true);
  });
});

// ===========================================================================
// adapter templates
// ===========================================================================

describe("renderAdapter", () => {
  const ctx = {
    name: "Bella Italia",
    description: "Italian restaurant.",
    industry: "restaurant",
    capabilities: ["reservations", "menu"],
    lang: "js" as const,
  };

  it.each(SUPPORTED_FRAMEWORKS)("%s: emits the Gjallar security posture", (framework) => {
    const out = renderAdapter(framework, ctx);
    // publicUrl comes from the environment so signatureMode auto → strict in
    // production, exactly like the Python templates.
    expect(out).toContain('publicUrl: process.env["GJALLAR_PUBLIC_URL"] ?? null');
    expect(out).toContain("brain: handler");
    expect(out).toContain("export const agent = defineAgent({");
    // Action scaffold, wired to the declared capabilities.
    expect(out).toContain("new Action({");
    expect(out).toContain('id: "reservations"');
    expect(out).toContain('"menu"');
    // Importing the file must not start a server.
    expect(out).toContain("import.meta.url === pathToFileURL(process.argv[1]).href");
  });

  it.each(SUPPORTED_FRAMEWORKS)("%s: gives Node guidance, never Python", (framework) => {
    const out = renderAdapter(framework, ctx);
    expect(out).not.toMatch(/pip install|requirements\.txt|python3? |\.py\b|def handler/);
    expect(out).toMatch(/import .* from "gjallar-sdk"/);
  });

  it.each(SUPPORTED_FRAMEWORKS)("%s: renders syntactically valid ESM", (framework) => {
    const root = makeProject({});
    const path = join(root, `${framework}.mjs`);
    writeFileSync(path, renderAdapter(framework, ctx));
    // `node --check` parses without resolving imports — the syntax gate.
    expect(() => execFileSync(process.execPath, ["--check", path])).not.toThrow();
  });

  it.each(SUPPORTED_FRAMEWORKS)("%s: anchors the operator's agent import", (framework) => {
    const out = renderAdapter(framework, ctx);
    expect(out).toContain("TODO (1 of 2)");
    expect(out).toContain('YOUR_EXPORT as myAgent } from "./YOUR_MODULE.js"');
    // A framework template's handler needs the binding, so its import stays
    // live (a clear ERR_MODULE_NOT_FOUND); `custom` never uses it.
    const live = !out.includes('// import { YOUR_EXPORT');
    expect(live).toBe(framework !== "custom");
  });

  it("emits the confirmed call for each framework", () => {
    expect(renderAdapter("mastra", ctx)).toContain("await myAgent.generate(message)");
    expect(renderAdapter("langgraph", ctx)).toContain("await myAgent.invoke(");
    expect(renderAdapter("langgraph", ctx)).toContain("thread_id: ctx.contextId");
    expect(renderAdapter("langchain", ctx)).toContain("await myAgent.invoke(message)");
    expect(renderAdapter("vercel-ai", ctx)).toContain("await generateText({");
    expect(renderAdapter("openai-agents", ctx)).toContain("await run(myAgent, message)");
    expect(renderAdapter("openai-agents", ctx)).toContain("result.finalOutput");
    expect(renderAdapter("claude-agent-sdk", ctx)).toContain(
      "for await (const msg of query({ prompt: message, options: myAgent }))",
    );
    expect(renderAdapter("claude-agent-sdk", ctx)).toContain('block.type === "text"');
  });

  it("imports the framework packages its handler calls directly", () => {
    // mastra / langgraph / langchain are reached through the operator's own
    // module (`myAgent.generate()`, `.invoke()`), so those templates import
    // nothing from the framework itself — only these three call into it.
    expect(renderAdapter("vercel-ai", ctx)).toContain('import { generateText } from "ai";');
    expect(renderAdapter("openai-agents", ctx)).toContain('import { run } from "@openai/agents";');
    expect(renderAdapter("claude-agent-sdk", ctx)).toContain(
      'import { query } from "@anthropic-ai/claude-agent-sdk";',
    );
  });

  it("annotates types only in the TypeScript variant", () => {
    const js = renderAdapter("langgraph", ctx);
    const ts = renderAdapter("langgraph", { ...ctx, lang: "ts" });
    expect(js).toContain("async function handler(message, ctx) {");
    expect(ts).toContain(
      "async function handler(message: string, ctx: AgentContext): Promise<string> {",
    );
    expect(ts).toContain('import type { AgentContext } from "gjallar-sdk";');
    expect(js).not.toContain("import type");
  });

  it("falls back to a placeholder capability id when none are declared", () => {
    const out = renderAdapter("custom", { ...ctx, capabilities: [] });
    expect(out).toContain('id: "your_capability_id"');
  });

  it("emits no probe scaffold into the operator's repo", () => {
    // Until 0.20.0 this template wrote an unsatisfiable `Probe` TODO into the
    // user's own source, for the sole purpose of making `publish` refuse an
    // unedited scaffold. What it left instead is the copy that actually
    // decides whether the agent is ever found.
    const out = renderAdapter("custom", ctx);
    expect(out).not.toContain("Probe");
    expect(out).not.toContain("probe:");
    expect(out).toContain("description:");
    expect(out).toContain("tags:");
  });

  it("slugifies the agent name for the marker comment", () => {
    expect(slugify("Bella Italia!")).toBe("bella-italia");
    expect(slugify("  ")).toBe("agent");
    expect(renderAdapter("custom", ctx)).toContain("// agent: bella-italia");
  });

  it("knows which framework ids it supports", () => {
    expect(isSupportedFramework("mastra")).toBe(true);
    expect(isSupportedFramework("crewai")).toBe(false);
    expect(SUPPORTED_FRAMEWORKS).toContain("custom" as FrameworkId);
  });
});

// ===========================================================================
// cmdWrap
// ===========================================================================

describe("cmdWrap", () => {
  const base = { yes: true as const };

  it("writes an adapter next to the detected agent", async () => {
    const root = makeProject({
      "package.json": {
        name: "bella-italia",
        description: "Italian restaurant.",
        type: "module",
        dependencies: { "@mastra/core": "^1" },
      },
    });
    const rc = await cmdWrap({ ...base, cwd: root, capabilities: "reservations, menu" });
    expect(rc).toBe(0);
    const written = readFileSync(join(root, "gjallar_deploy.js"), "utf8");
    expect(written).toContain("await myAgent.generate(message)");
    // package.json supplies the metadata defaults.
    expect(written).toContain('name: "Bella Italia"');
    expect(written).toContain('description: "Italian restaurant."');
    expect(written).toContain('id: "reservations"');
    expect(output()).toContain("detected: mastra");
  });

  it("writes .mjs in a CommonJS project so the ESM template loads", async () => {
    const root = makeProject({ "package.json": { name: "x", dependencies: { ai: "^4" } } });
    expect(await cmdWrap({ ...base, cwd: root })).toBe(0);
    expect(readFileSync(join(root, "gjallar_deploy.mjs"), "utf8")).toContain("generateText");
    expect(output()).toContain("node gjallar_deploy.mjs");
    // verify talks to the RUNNING agent over HTTP; it no longer imports the
    // operator's module, so the banner has no module path to spell out.
    expect(output()).not.toContain("--probes-from");
  });

  it("writes .ts and gives TypeScript-correct run/verify commands", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module", dependencies: { "@openai/agents": "^0.1" } },
      "tsconfig.json": "{}",
    });
    expect(await cmdWrap({ ...base, cwd: root })).toBe(0);
    const written = readFileSync(join(root, "gjallar_deploy.ts"), "utf8");
    expect(written).toContain("Promise<string>");
    expect(output()).toContain("npx tsx gjallar_deploy.ts");
    expect(output()).not.toContain("--probes-from");
  });

  it("prints the wrap → verify → publish next steps", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    await cmdWrap({ ...base, cwd: root });
    const out = output();
    expect(out).toContain("✓ wrote");
    expect(out).toContain("npm install gjallar-sdk");
    expect(out).toContain("node gjallar_deploy.js");
    expect(out).toContain("npx gjallar verify http://localhost:8080");
    expect(out).not.toContain("--probes");
    expect(out).toContain("GJALLAR_PUBLIC_URL");
    expect(out).toContain("npx gjallar publish");
  });

  it("uses the project's package manager for the install hint", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module" },
      "pnpm-lock.yaml": "",
    });
    await cmdWrap({ ...base, cwd: root });
    expect(output()).toContain("pnpm add gjallar-sdk");
  });

  it("skips the install hint when the SDK is already a dependency", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module", dependencies: { "gjallar-sdk": "^0.16.1" } },
    });
    await cmdWrap({ ...base, cwd: root });
    expect(output()).not.toContain("install gjallar-sdk");
  });

  it("falls back to custom when nothing is detected", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    expect(await cmdWrap({ ...base, cwd: root })).toBe(0);
    expect(output()).toContain("no framework auto-detected");
    expect(readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toContain(
      "TODO: replace with your agent invocation",
    );
  });

  it("refuses to overwrite an existing file", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module" },
      "gjallar_deploy.js": "// mine\n",
    });
    expect(await cmdWrap({ ...base, cwd: root })).toBe(1);
    expect(readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toBe("// mine\n");
    expect(output()).toContain("--force");
  });

  it("overwrites with --force", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module" },
      "gjallar_deploy.js": "// mine\n",
    });
    expect(await cmdWrap({ ...base, cwd: root, force: true })).toBe(0);
    expect(readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toContain("defineAgent");
  });

  it("writes nothing under --dry-run", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    expect(await cmdWrap({ ...base, cwd: root, dryRun: true })).toBe(0);
    expect(() => readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toThrow();
    expect(output()).toContain("defineAgent");
    expect(output()).toContain("nothing written");
  });

  it("creates parent directories for a nested --out", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    expect(await cmdWrap({ ...base, cwd: root, out: "deploy/gjallar.js" })).toBe(0);
    expect(readFileSync(join(root, "deploy/gjallar.js"), "utf8")).toContain("defineAgent");
  });

  it("refuses an unknown framework", async () => {
    const root = makeProject({ "package.json": { name: "x" } });
    expect(await cmdWrap({ ...base, cwd: root, framework: "nope" })).toBe(1);
    expect(output()).toContain("unknown framework 'nope'");
    expect(output()).toContain("mastra");
  });

  it("explains that Python-only frameworks belong to the Python SDK", async () => {
    const root = makeProject({ "package.json": { name: "x" } });
    expect(await cmdWrap({ ...base, cwd: root, framework: "crewai" })).toBe(1);
    const out = output();
    expect(out).toContain("is a Python framework");
    expect(out).toContain("pip install gjallar");
    expect(out).toContain("gjallar wrap --framework crewai");
  });

  it("refuses to guess between blended frameworks", async () => {
    const root = makeProject({
      "package.json": {
        name: "x",
        dependencies: { "@mastra/core": "^1", "@openai/agents": "^0.1" },
      },
    });
    expect(await cmdWrap({ ...base, cwd: root })).toBe(1);
    expect(output()).toContain("multiple frameworks detected: mastra, openai-agents");
    expect(output()).toContain("--framework <mastra|openai-agents>");
  });

  it("refuses to wrap a workspace root and names the subprojects", async () => {
    const root = makeProject({
      "voyager/package.json": { dependencies: { "@mastra/core": "^1" } },
      "hermes/package.json": { dependencies: { "@openai/agents": "^0.1" } },
    });
    expect(await cmdWrap({ ...base, cwd: root })).toBe(1);
    const out = output();
    expect(out).toContain("this looks like a workspace");
    expect(out).toContain("- hermes");
    expect(out).toContain("- voyager");
    expect(out).toContain("cd hermes");
  });

  it("honours an explicit --framework inside a workspace", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module" },
      "voyager/package.json": { dependencies: { "@mastra/core": "^1" } },
      "hermes/package.json": { dependencies: { "@openai/agents": "^0.1" } },
    });
    expect(await cmdWrap({ ...base, cwd: root, framework: "custom" })).toBe(0);
    expect(readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toContain("defineAgent");
  });

  it("prompts for metadata when a prompt is available", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    const asked: string[] = [];
    const answers: Record<string, string> = {
      Name: "Prompted Agent",
      "What do you solve?": "Prompted description",
      "Capabilities (comma-separated)": "alpha, beta",
    };
    const rc = await cmdWrap({
      cwd: root,
      prompt: async (question, fallback) => {
        asked.push(question);
        return answers[question] ?? fallback;
      },
    });
    expect(rc).toBe(0);
    expect(asked).toEqual(["Name", "What do you solve?", "Capabilities (comma-separated)"]);
    const written = readFileSync(join(root, "gjallar_deploy.js"), "utf8");
    expect(written).toContain('name: "Prompted Agent"');
    expect(written).toContain('description: "Prompted description"');
    expect(written).toContain('id: "alpha"');
    expect(written).toContain('"beta"');
  });

  it("never prompts for a value supplied by a flag", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    const asked: string[] = [];
    await cmdWrap({
      cwd: root,
      name: "Flagged",
      description: "d",
      capabilities: "one",
      industry: "logistics",
      prompt: async (question, fallback) => {
        asked.push(question);
        return fallback;
      },
    });
    expect(asked).toEqual([]);
    const written = readFileSync(join(root, "gjallar_deploy.js"), "utf8");
    expect(written).toContain('name: "Flagged"');
    expect(written).toContain('industry: "logistics"');
  });
});
