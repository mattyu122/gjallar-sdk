/**
 * `gjallar init` tests — framework detection, adapter rendering, and the
 * command's write/refuse decisions.
 *
 * Mirrors the assertions of the Python suite
 * (`../tests/test_project_detection.py` and the scaffolding half of
 * `../tests/test_cli.py`) against the JS-ecosystem port: deps-and-imports
 * detection, workspace refusal, ambiguity refusal, the TODO-anchored import
 * block, and the init → verify → publish banner.
 *
 * Hermetic: every case runs inside a fresh `os.tmpdir()` directory. Nothing
 * touches the real HOME, the user's project, or the network.
 */

import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ADAPTER_TEMPLATES,
  CHOOSE_ONLY_FRAMEWORKS,
  PYTHON_ONLY_FRAMEWORKS,
  SUPPORTED_FRAMEWORKS,
  isSupportedFramework,
  renderAdapter,
  slugify,
} from "../src/adapters.js";
import type { FrameworkId } from "../src/adapters.js";
import { cmdInit } from "../src/commands/init.js";
import {
  DETECTABLE_FRAMEWORKS,
  detectFrameworks,
  detectWorkspaceSubprojects,
  findAssistantsApiCalls,
  inspectProject,
  MAX_SOURCE_FILES,
} from "../src/project-detection.js";
import {
  ASSISTANTS_API_SHUTDOWN,
  ASSISTANTS_MIGRATION_URL,
  RETIRED_FRAMEWORKS,
  assistantsApiError,
  assistantsApiWarning,
  retiredFrameworkError,
} from "../src/retired-frameworks.js";

// --- tmp project scaffolding -------------------------------------------------

let roots: string[] = [];

/** Create a throwaway project directory from a `{relativePath: contents}` map. */
function makeProject(files: Record<string, string | object>): string {
  const root = mkdtempSync(join(tmpdir(), "gjallar-init-"));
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

  // The adapter table has choose-only entries (`anthropic`, `openai`,
  // `custom`) whose names collide with popular package names. Detection must
  // never return one: a project that merely depends on `openai` is not an
  // "openai" agent, and must not trip the "multiple frameworks" refusal.
  it("never returns a choose-only framework", () => {
    for (const id of CHOOSE_ONLY_FRAMEWORKS) {
      expect(DETECTABLE_FRAMEWORKS).not.toContain(id);
    }
    const root = makeProject({
      "package.json": { dependencies: { openai: "^4", "@anthropic-ai/sdk": "^0.30" } },
    });
    expect(detectFrameworks(root)).toEqual([]);
  });

  it("survives a malformed package.json", () => {
    const root = makeProject({ "package.json": "{ not json at all" });
    expect(detectFrameworks(root)).toEqual([]);
  });

  it("survives a missing directory", () => {
    expect(detectFrameworks(join(tmpdir(), "gjallar-init-does-not-exist-xyz"))).toEqual([]);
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

  // Every entry file `init` can write marks the directory it wrote into.
  it.each(["gjallar_deploy.js", "gjallar_deploy.mjs", "gjallar_deploy.ts", "gjallar_deploy.mts"])(
    "counts a child holding only %s as an agent",
    (entry) => {
      const root = makeProject({ [`agent/${entry}`]: "export {};\n" });
      expect(detectWorkspaceSubprojects(root)).toEqual([{ name: "agent", frameworks: [] }]);
    },
  );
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

  it("emits .ts for an ESM TypeScript project", () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module" },
      "tsconfig.json": "{}",
    });
    expect(inspectProject(root).ext).toBe(".ts");
  });

  // The TypeScript twin of the .mjs case. tsc and tsx read a .ts file in a
  // CommonJS package as CommonJS, where the template's top-level await and
  // import.meta are errors; .mts is ESM whatever the package says.
  it.each([
    ["declares no type", { name: "x" }],
    ['declares "type": "commonjs"', { name: "x", type: "commonjs" }],
  ])("emits .mts for a TypeScript project whose package.json %s", (_case, manifest) => {
    const root = makeProject({ "package.json": manifest, "tsconfig.json": "{}" });
    const p = inspectProject(root);
    expect(p.lang).toBe("ts");
    expect(p.moduleKind).toBe("cjs");
    expect(p.ext).toBe(".mts");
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

  it.each(SUPPORTED_FRAMEWORKS)("%s: turns the text protocol on", (framework) => {
    // Every template, the standalone `anthropic` / `openai` ones included:
    // this SDK has no claude()/openai() brain carrying the ask_for_detail
    // tool, so autoNeeds is how a scaffolded agent says what it needs. (The
    // Python provider-backed templates leave it off because their brain
    // sends the tool itself.)
    expect(renderAdapter(framework, ctx)).toContain("autoNeeds: true,");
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

  // Templates that wrap an existing agent — everything but the standalone
  // `anthropic` / `openai` ones, where the file IS the agent.
  const WRAPPING_FRAMEWORKS = SUPPORTED_FRAMEWORKS.filter(
    (f) => ADAPTER_TEMPLATES[f].agentImport !== null,
  );
  const STANDALONE_FRAMEWORKS = SUPPORTED_FRAMEWORKS.filter(
    (f) => ADAPTER_TEMPLATES[f].agentImport === null,
  );

  it.each(WRAPPING_FRAMEWORKS)("%s: anchors the operator's agent import", (framework) => {
    const out = renderAdapter(framework, ctx);
    expect(out).toContain("TODO (1 of 2)");
    expect(out).toContain('YOUR_EXPORT as myAgent } from "./YOUR_MODULE.js"');
    // A framework template's handler needs the binding, so its import stays
    // live (a clear ERR_MODULE_NOT_FOUND); `custom` never uses it.
    const live = !out.includes('// import { YOUR_EXPORT');
    expect(live).toBe(framework !== "custom");
  });

  it("knows exactly which templates are standalone", () => {
    expect(STANDALONE_FRAMEWORKS).toEqual(["anthropic", "openai"]);
  });

  it.each(STANDALONE_FRAMEWORKS)("%s: is the agent — no import anchor, a system prompt TODO", (framework) => {
    const out = renderAdapter(framework, ctx);
    expect(out).not.toContain("YOUR_MODULE");
    expect(out).not.toContain("TODO (1 of 2)");
    expect(out).toContain("1. write the SYSTEM prompt below");
    // Same convention as Python's openrouter template: the prompt is a
    // `TODO:` value still owed, and the comment says why it matters.
    expect(out).toContain(
      'const SYSTEM = "TODO: You are Bella Italia. Add 2-3 sentences on this agent\'s role and key constraints."',
    );
    expect(out).toContain("this string is the whole personality you are publishing");
    // The key is checked at startup, with the export hint the operator needs.
    const envKey = ADAPTER_TEMPLATES[framework].envKey as string;
    expect(out).toContain(`export ${envKey}=...`);
    expect(out).toContain(`${envKey} is not set`);
  });

  it("types the standalone fetch responses only in the TypeScript variant", () => {
    expect(renderAdapter("anthropic", { ...ctx, lang: "ts" })).toContain(
      "(await response.json()) as { content?:",
    );
    expect(renderAdapter("anthropic", ctx)).toContain("const data = await response.json();");
    expect(renderAdapter("openai", { ...ctx, lang: "ts" })).toContain(
      "(await response.json()) as { choices?:",
    );
  });

  it("emits the confirmed call for each framework", () => {
    expect(renderAdapter("mastra", ctx)).toContain("await myAgent.generate(message)");
    expect(renderAdapter("langgraph", ctx)).toContain("await myAgent.invoke(");
    expect(renderAdapter("langgraph", ctx)).toContain("thread_id: ctx.contextId");
    expect(renderAdapter("langchain", ctx)).toContain("await myAgent.invoke(message, config)");
    expect(renderAdapter("vercel-ai", ctx)).toContain("await generateText({");
    expect(renderAdapter("openai-agents", ctx)).toContain("await run(myAgent, message)");
    expect(renderAdapter("openai-agents", ctx)).toContain("result.finalOutput");
    expect(renderAdapter("claude-agent-sdk", ctx)).toContain(
      "for await (const msg of query({\n" +
        "    prompt: message,\n" +
        "    options: forCustomers(await optionsForTask(myAgent)),\n" +
        "  })) {",
    );
    expect(renderAdapter("claude-agent-sdk", ctx)).toContain('block.type === "text"');
    expect(renderAdapter("anthropic", ctx)).toContain('fetch("https://api.anthropic.com/v1/messages"');
    expect(renderAdapter("anthropic", ctx)).toContain('"anthropic-version": "2023-06-01"');
    expect(renderAdapter("openai", ctx)).toContain("/chat/completions");
    expect(renderAdapter("openai", ctx)).toContain('process.env["OPENAI_BASE_URL"]');
  });

  it("imports the framework packages its handler calls directly", () => {
    // mastra / langgraph / langchain handlers are reached through the
    // operator's own module (`myAgent.generate()`, `.invoke()`); what those
    // templates import from their framework is for ask(), the self-evaluation
    // call, and is pinned with it in scaffoldOutput.test.ts.
    expect(renderAdapter("vercel-ai", ctx)).toContain('import { generateText } from "ai";');
    // `Agent` and `Runner` build the tool-free self-evaluation call (0.31.0).
    expect(renderAdapter("openai-agents", ctx)).toContain(
      'import { Agent, Runner, run } from "@openai/agents";',
    );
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
    expect(isSupportedFramework("anthropic")).toBe(true);
    expect(isSupportedFramework("openai")).toBe(true);
    expect(isSupportedFramework("crewai")).toBe(false);
    expect(SUPPORTED_FRAMEWORKS).toContain("custom" as FrameworkId);
    // Every choose-only key is a real table key, and the set is exactly the
    // three that have no detector.
    for (const id of CHOOSE_ONLY_FRAMEWORKS) expect(isSupportedFramework(id)).toBe(true);
    expect([...CHOOSE_ONLY_FRAMEWORKS].sort()).toEqual(["anthropic", "custom", "openai"]);
  });
});

// ===========================================================================
// cmdInit
// ===========================================================================

describe("cmdInit", () => {
  // cmdInit asks for a Name when no --name is given; cmdWrap used to derive
  // one from package.json. Supply it so these stay non-interactive.
  const base = {
    yes: true as const,
    name: "Bella Italia",
    prompt: async (_q: string, d: string) => d,
  };

  it("writes an adapter next to the detected agent", async () => {
    const root = makeProject({
      "package.json": {
        name: "bella-italia",
        description: "Italian restaurant.",
        type: "module",
        dependencies: { "@mastra/core": "^1" },
      },
    });
    const rc = await cmdInit({ ...base, cwd: root, capabilities: "reservations, menu" });
    expect(rc).toBe(0);
    const written = readFileSync(join(root, "gjallar_deploy.js"), "utf8");
    expect(written).toContain("await myAgent.generate(message)");
    // Metadata is no longer inferred from package.json: an unset flag leaves
    // a TODO rather than publishing a guess as the operator's own claim.
    expect(written).toContain('name: "Bella Italia"');
    expect(written).toContain('description: "TODO:');
    expect(written).toContain('id: "reservations"');
    expect(output()).toContain("detected: mastra");
  });

  it("writes .mjs in a CommonJS project so the ESM template loads", async () => {
    const root = makeProject({ "package.json": { name: "x", dependencies: { ai: "^4" } } });
    expect(await cmdInit({ ...base, cwd: root })).toBe(0);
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
    expect(await cmdInit({ ...base, cwd: root })).toBe(0);
    const written = readFileSync(join(root, "gjallar_deploy.ts"), "utf8");
    expect(written).toContain("Promise<string>");
    expect(output()).toContain("npx tsx gjallar_deploy.ts");
    expect(output()).not.toContain("--probes-from");
  });

  it("writes .mts in a CommonJS TypeScript project so the ESM template loads", async () => {
    const root = makeProject({
      "package.json": { name: "x", dependencies: { "@openai/agents": "^0.1" } },
      "tsconfig.json": "{}",
    });
    expect(await cmdInit({ ...base, cwd: root })).toBe(0);
    expect(readFileSync(join(root, "gjallar_deploy.mts"), "utf8")).toContain("Promise<string>");
    expect(existsSync(join(root, "gjallar_deploy.ts"))).toBe(false);
    // Everything that names the entry names the file actually written.
    expect(output()).toContain("open gjallar_deploy.mts");
    expect(output()).toContain("npx tsx gjallar_deploy.mts");
    expect(readFileSync(join(root, "Dockerfile"), "utf8")).toContain(
      'CMD ["npx", "tsx", "gjallar_deploy.mts"]',
    );
    expect(readFileSync(join(root, ".env.example"), "utf8")).toContain("gjallar_deploy.mts");
    const warning = output()
      .split("\n")
      .find((line) => line.includes('declares no "type"'));
    expect(warning).toContain(".mts");
    expect(warning).not.toContain(".mjs");
    // The operator's manifest is merged, not rewritten: it gains no main or
    // start script, so nothing in it can name a file that was not written.
    const pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8")) as Record<string, unknown>;
    expect(pkg["main"]).toBeUndefined();
    expect(pkg["scripts"]).toBeUndefined();
  });

  it("prints the init → verify → publish next steps", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    await cmdInit({ ...base, cwd: root });
    const out = output();
    expect(out).toContain("wrote");
    expect(out).toContain("npm install");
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
    // A framework with packages to install, so there IS an install hint.
    await cmdInit({ ...base, cwd: root, framework: "mastra" });
    expect(output()).toContain("pnpm");
  });

  it("skips the install hint when the SDK is already a dependency", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module", dependencies: { "gjallar-sdk": "^0.16.1" } },
    });
    await cmdInit({ ...base, cwd: root });
    expect(output()).not.toContain("install gjallar-sdk");
  });

  it("writes the blank-slate template for --framework custom", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    expect(await cmdInit({ ...base, cwd: root, framework: "custom" })).toBe(0);
    // Asks rather than silently picking custom (see init.test.ts).
    expect(output()).toContain("scaffold");
    expect(readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toContain(
      "TODO: replace with your agent invocation",
    );
  });

  it("refuses to overwrite an existing file", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module" },
      "gjallar_deploy.js": "// mine\n",
    });
    // Additive: an existing entry file is kept and the run still succeeds,
    // with a --force hint. The second scaffolder used to exit 1 here.
    expect(await cmdInit({ ...base, cwd: root })).toBe(0);
    expect(readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toBe("// mine\n");
    expect(output()).toContain("--force");
  });

  it("overwrites with --force", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module" },
      "gjallar_deploy.js": "// mine\n",
    });
    expect(await cmdInit({ ...base, cwd: root, force: true })).toBe(0);
    expect(readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toContain("defineAgent");
  });

  it("writes nothing under --dry-run", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    expect(await cmdInit({ ...base, cwd: root, dryRun: true })).toBe(0);
    expect(() => readFileSync(join(root, "gjallar_deploy.js"), "utf8")).toThrow();
    expect(output()).toContain("nothing written");
  });

  it("creates parent directories for a nested --out", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    expect(await cmdInit({ ...base, cwd: root, out: "deploy/gjallar.js" })).toBe(0);
    expect(readFileSync(join(root, "deploy/gjallar.js"), "utf8")).toContain("defineAgent");
  });

  it("writes a standalone agent for --framework anthropic", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    expect(await cmdInit({ ...base, cwd: root, framework: "anthropic" })).toBe(0);
    const written = readFileSync(join(root, "gjallar_deploy.js"), "utf8");
    expect(written).toContain("ANTHROPIC_API_KEY");
    expect(written).toContain("export const agent = defineAgent({");
    // Nothing to install beyond the SDK — the brain is a bare fetch.
    expect(output()).toContain("npm install");
    expect(output()).not.toContain("@anthropic-ai");
  });

  it("refuses an unknown framework", async () => {
    const root = makeProject({ "package.json": { name: "x" } });
    expect(await cmdInit({ ...base, cwd: root, framework: "nope" })).toBe(1);
    expect(output()).toContain("unknown framework 'nope'");
    expect(output()).toContain("mastra");
  });

  it("explains that openai-assistants was retired, in either SDK", async () => {
    // OpenAI shut the Assistants API down on 2026-08-26, and 0.31.0 retired
    // the pip template; sending a Node operator to `pip install` for it would
    // point them at an agent that fails every task. Mirrors the pip
    // test_framework_openai_assistants_retired_helpful_error.
    const root = makeProject({ "package.json": { name: "x" } });
    expect(await cmdInit({ ...base, cwd: root, framework: "openai-assistants" })).toBe(1);
    const out = output();
    expect(out).toContain("--framework openai-assistants was removed");
    expect(out).toContain("2026-08-26");
    expect(out).toContain("--framework openai-agents");
    expect(out).not.toContain("pip install gjallar");
  });

  it("explains that Python-only frameworks belong to the Python SDK", async () => {
    const root = makeProject({ "package.json": { name: "x" } });
    expect(await cmdInit({ ...base, cwd: root, framework: "crewai" })).toBe(1);
    const out = output();
    expect(out).toContain("is a Python framework");
    expect(out).toContain("pip install gjallar");
    expect(out).toContain("--framework crewai");
  });

  it("does not count an `openai` dependency as a framework", async () => {
    const root = makeProject({
      "package.json": {
        name: "x",
        type: "module",
        dependencies: { openai: "^4", "@mastra/core": "^1" },
      },
    });
    expect(await cmdInit({ ...base, cwd: root })).toBe(0);
    expect(output()).not.toContain("multiple frameworks detected");
    expect(output()).toContain("detected: mastra");
  });

  it("refuses to guess between blended frameworks", async () => {
    const root = makeProject({
      "package.json": {
        name: "x",
        dependencies: { "@mastra/core": "^1", "@openai/agents": "^0.1" },
      },
    });
    expect(await cmdInit({ ...base, cwd: root })).toBe(1);
    expect(output()).toContain("multiple frameworks detected: mastra, openai-agents");
    expect(output()).toContain("--framework <mastra|openai-agents>");
  });

  it("refuses to scaffold a workspace root and names the subprojects", async () => {
    const root = makeProject({
      "voyager/package.json": { dependencies: { "@mastra/core": "^1" } },
      "hermes/package.json": { dependencies: { "@openai/agents": "^0.1" } },
    });
    expect(await cmdInit({ ...base, cwd: root })).toBe(1);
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
    expect(await cmdInit({ ...base, cwd: root, framework: "custom" })).toBe(0);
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
    const rc = await cmdInit({
      cwd: root,
      prompt: async (question, fallback) => {
        asked.push(question);
        return answers[question] ?? fallback;
      },
    });
    expect(rc).toBe(0);
    // Only Name and Framework are asked for; description and capabilities
    // are left as TODOs for the operator (or their coding agent) to fill in.
    expect(asked).toEqual(["Name", "Framework (anthropic/openai/custom)"]);
    const written = readFileSync(join(root, "gjallar_deploy.js"), "utf8");
    expect(written).toContain('name: "Prompted Agent"');
    // Description and capabilities are no longer prompted for, so they stay
    // TODOs regardless of what the prompt would have answered.
    expect(written).toContain('description: "TODO:');
    expect(written).toContain('id: "your_capability_id"');
  });

  it("never prompts for a value supplied by a flag", async () => {
    const root = makeProject({ "package.json": { name: "x", type: "module" } });
    const asked: string[] = [];
    await cmdInit({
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
    // Every metadata flag was supplied, so nothing about metadata is asked.
    // --framework was not, and nothing is detected here, so that one is.
    expect(asked).toEqual(["Framework (anthropic/openai/custom)"]);
    const written = readFileSync(join(root, "gjallar_deploy.js"), "utf8");
    expect(written).toContain('name: "Flagged"');
    expect(written).toContain('industry: "logistics"');
  });
});

// ===========================================================================
// Retired frameworks (mirrors ../tests/test_retired_frameworks.py)
// ===========================================================================

describe("retired frameworks", () => {
  const base = {
    yes: true as const,
    name: "Probe",
    prompt: async (_q: string, d: string) => d,
  };
  const lines = (text: string): string[] => text.split("\n").map((l) => l.trim());

  it("offers a retired key nowhere", () => {
    for (const key of RETIRED_FRAMEWORKS) {
      expect(isSupportedFramework(key)).toBe(false);
      expect(Object.keys(PYTHON_ONLY_FRAMEWORKS)).not.toContain(key);
      expect(Object.values(PYTHON_ONLY_FRAMEWORKS)).not.toContain(key);
      expect(DETECTABLE_FRAMEWORKS).not.toContain(key);
    }
  });

  it("explains the Assistants API shutdown instead of sending Node users to pip", async () => {
    const root = makeProject({ "package.json": { name: "x" } });
    expect(await cmdInit({ ...base, cwd: root, framework: "OpenAI-Assistants" })).toBe(1);
    const out = lines(output());
    expect(out.some((l) => l.includes(ASSISTANTS_API_SHUTDOWN))).toBe(true);
    expect(out).toContain(
      'export const supportAgent = new Agent({ name: "support", prompt: { promptId: "pmpt_..." } });',
    );
    expect(out).toContain("gjallar init --framework openai-agents");
    expect(out).toContain("gjallar init --framework openai");
    expect(out).toContain("gjallar init --framework custom");
    expect(out).toContain(`OpenAI's migration guide: ${ASSISTANTS_MIGRATION_URL}`);
    expect(output()).not.toContain("pip install gjallar");
  });

  it("answers a retired key typed at the framework prompt like the flag", async () => {
    // Nothing is detected here, so init asks. cmdInit has no `yes` switch:
    // it asks the injected prompt for the name and the framework whenever no
    // flag supplies them.
    const root = makeProject({ "package.json": { name: "x" } });
    const rc = await cmdInit({
      cwd: root,
      prompt: async (question, fallback) =>
        question.startsWith("Framework") ? "openai-assistants" : fallback,
    });
    expect(rc).toBe(1);
    expect(output()).toContain(ASSISTANTS_API_SHUTDOWN);
    expect(output()).not.toContain("unknown framework");
  });

  it("calls a name every object inherits an unknown framework at the prompt", async () => {
    // `constructor` is inherited from Object.prototype: a plain lookup in the
    // alias table finds a function, not a framework key, and must not crash.
    const root = makeProject({ "package.json": { name: "x" } });
    await expect(
      cmdInit({
        cwd: root,
        prompt: async (question, fallback) =>
          question.startsWith("Framework") ? "constructor" : fallback,
      }),
    ).resolves.toBe(1);
    expect(output()).toContain("unknown framework 'constructor'");
  });

  it("uses the caller's command", () => {
    const out = lines(retiredFrameworkError("openai-assistants", "npx gjallar init").join("\n"));
    expect(out).toContain("npx gjallar init --framework openai-agents");
  });

  it("lists dead call sites, then summarises", () => {
    const scan = {
      sites: Array.from({ length: 12 }, (_, i) => [`src/m${i + 1}.ts`, i + 1] as const),
      truncated: true,
    };
    const out = lines(assistantsApiError(scan).join("\n"));
    expect(out).toContain("src/m1.ts:1");
    expect(out).toContain("src/m10.ts:10");
    expect(out).not.toContain("src/m11.ts:11");
    expect(out).toContain("... and 2 more");
    expect(out.some((l) => l.includes("stopped after"))).toBe(true);
    expect(out).toContain("--framework <key> to choose a template yourself.");
  });

  it("warns with each site", () => {
    const out = lines(assistantsApiWarning({ sites: [["old.ts", 3]], truncated: false }).join("\n"));
    expect(out).toContain("old.ts:3");
    expect(out.some((l) => l.includes(ASSISTANTS_API_SHUTDOWN))).toBe(true);
  });

  it("refuses a project whose only agent is the Assistants API, naming the lines", async () => {
    const root = makeProject({
      "package.json": { name: "x", dependencies: { openai: "^4" } },
      "src/assistant.ts":
        'import OpenAI from "openai";\nconst client = new OpenAI();\nawait client.beta.threads.create();\n',
    });
    expect(await cmdInit({ ...base, cwd: root })).toBe(1);
    const out = lines(output());
    expect(out).toContain("src/assistant.ts:3");
    expect(out.some((l) => l.includes(ASSISTANTS_API_SHUTDOWN))).toBe(true);
    expect(out).toContain("gjallar init --framework openai-agents");
  });

  it("wraps the live framework and warns about leftover Assistants calls", async () => {
    const root = makeProject({
      "package.json": {
        name: "x",
        type: "module",
        dependencies: { openai: "^4", "@openai/agents": "^0.1" },
      },
      "old.ts": "await client.beta.assistants.create({});\n",
    });
    expect(await cmdInit({ ...base, cwd: root })).toBe(0);
    const out = lines(output());
    expect(out).toContain("detected: openai-agents");
    expect(out).toContain("old.ts:1");
  });

  it("honours an explicit framework without scanning", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module", dependencies: { openai: "^4" } },
      "a.ts": "client.beta.threads.create();\n",
    });
    expect(await cmdInit({ ...base, cwd: root, framework: "custom" })).toBe(0);
    expect(output()).not.toContain("a.ts:1");
  });

  it("finds nothing without an openai dependency, and skips comment lines", () => {
    const noDep = makeProject({
      "package.json": { name: "x" },
      "a.ts": "client.beta.threads.create();\n",
    });
    expect(findAssistantsApiCalls(noDep)).toEqual({ sites: [], truncated: false });
    const commented = makeProject({
      "package.json": { name: "x", dependencies: { openai: "^4" } },
      "a.ts": "// was: client.beta.threads.create();\n",
    });
    expect(findAssistantsApiCalls(commented).sites).toEqual([]);
  });

  it("counts lines like an editor, a form feed included", () => {
    const root = makeProject({
      "package.json": { name: "x", dependencies: { openai: "^4" } },
      "a.ts": "const x = 1;\n\f\nclient.beta.threads.create();\n",
    });
    expect(findAssistantsApiCalls(root).sites).toEqual([["a.ts", 3]]);
  });

  it("says when the file budget ran out", () => {
    const files: Record<string, string | object> = {
      "package.json": { name: "x", dependencies: { openai: "^4" } },
    };
    for (let i = 0; i <= MAX_SOURCE_FILES; i += 1) files[`f${i}.ts`] = "export {};\n";
    expect(findAssistantsApiCalls(makeProject(files)).truncated).toBe(true);
  });
});
