/**
 * Twin of tests/test_tool_formats.py — same invariants, same boundaries,
 * same single-source-of-truth property. The cross-language block at the
 * bottom reads the PYTHON module off disk and pins the registry AND the
 * three values that reach the model — tool name, description, parameter
 * schema — so the two languages cannot drift without a red build.
 *
 * Its mirror lives in the Python suite and is the load-bearing half: CI runs
 * `npm test` only when `typescript/**` changes, so a Python-only rename never
 * reaches this file. pytest has no such path filter.
 */

import { describe, expect, it } from "vitest";
import { NEED_INPUT_PARAMETERS_SCHEMA } from "../src/needs.js";
import { needInputToolSpec } from "../src/toolFormats.js";

it("Gemini needs use JSON Schema without dropping runtime constraints", () => {
  const declaration = (needInputToolSpec("gemini") as any).functionDeclarations[0];
  expect(declaration.parametersJsonSchema).toBe(NEED_INPUT_PARAMETERS_SCHEMA);
  expect(declaration).not.toHaveProperty("parameters");
});

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  PARAMETERS_SCHEMA,
  model,
  PROVIDER_FORMATS,
  TOOL_DESCRIPTION,
  TOOL_NAME,
  recallTool,
  recallToolFunction,
  resolveFormat,
} from "../src/toolFormats.js";

describe("envelope shapes", () => {
  it("openai envelope", () => {
    const t = recallTool("openai") as any;
    expect(t.type).toBe("function");
    expect(t.function.name).toBe(TOOL_NAME);
    expect(t.function.parameters).toBe(PARAMETERS_SCHEMA);
  });

  it("anthropic envelope has no OpenAI wrapper key", () => {
    const t = recallTool("anthropic") as any;
    expect(t.input_schema).toBe(PARAMETERS_SCHEMA);
    expect(t.type).toBeUndefined();
  });

  it("gemini envelope is camelCase — the JS SDK silently drops snake_case", () => {
    // Verified against @google/genai's request converter: it copies only
    // whitelisted camelCase keys, so "function_declarations" would mean the
    // tool never reaches the model, with no error anywhere.
    const t = recallTool("gemini") as any;
    expect(t.functionDeclarations).toHaveLength(1);
    expect(t.function_declarations).toBeUndefined();
    expect(t.functionDeclarations[0].parameters).toBe(PARAMETERS_SCHEMA);
  });

  it("openai-responses envelope is flattened", () => {
    const t = recallTool("responses") as any;
    expect(t.name).toBe(TOOL_NAME);
    expect(t.function).toBeUndefined();
  });

  it("bedrock envelope", () => {
    const t = recallTool("bedrock") as any;
    expect(t.toolSpec.inputSchema.json).toBe(PARAMETERS_SCHEMA);
  });

  it("default is the openai envelope", () => {
    expect(recallTool()).toEqual(recallTool("openai"));
  });
});

describe("single source of truth", () => {
  it("every envelope carries the same name and description", () => {
    const extract: Record<string, (t: any) => [string, string]> = {
      openai: (t) => [t.function.name, t.function.description],
      anthropic: (t) => [t.name, t.description],
      gemini: (t) => [t.functionDeclarations[0].name, t.functionDeclarations[0].description],
      bedrock: (t) => [t.toolSpec.name, t.toolSpec.description],
    };
    for (const [family, get] of Object.entries(extract)) {
      const [name, desc] = get(recallTool(family));
      expect(name, family).toBe(TOOL_NAME);
      expect(desc, family).toBe(TOOL_DESCRIPTION);
    }
  });

  it("description keeps its load-bearing sentences", () => {
    expect(TOOL_DESCRIPTION).toContain("Do NOT use it");
    expect(TOOL_DESCRIPTION).toContain("CURRENT conversation");
    expect(TOOL_DESCRIPTION).toContain("may be empty");
  });
});

describe("provider resolution", () => {
  it("every registered provider resolves", () => {
    for (const p of Object.keys(PROVIDER_FORMATS)) {
      expect(["openai", "openai-responses", "anthropic", "gemini", "bedrock"]).toContain(
        resolveFormat(p),
      );
    }
  });

  it("the providers from the original request land where expected", () => {
    for (const p of ["deepseek", "openai", "qwen", "groq", "minimax", "kimi", "meta"]) {
      expect(resolveFormat(p), p).toBe("openai");
    }
    expect(resolveFormat("claude")).toBe("anthropic");
    expect(resolveFormat("gemini")).toBe("gemini");
  });

  it("model names resolve too", () => {
    const cases: Record<string, string> = {
      "deepseek-chat": "openai",
      "gpt-4o": "openai",
      "qwen-max": "openai",
      "moonshot-v1-8k": "openai",
      "kimi-k2": "openai",
      "abab6.5s-chat": "openai",
      "llama-3.3-70b-versatile": "openai",
      "grok-2": "openai",
      "claude-opus-5": "anthropic",
      "gemini-2.0-flash": "gemini",
    };
    for (const [model, family] of Object.entries(cases)) {
      expect(resolveFormat(model), model).toBe(family);
    }
  });

  it("bedrock model ids beat vendor-prefix sniffing", () => {
    for (const mid of [
      "anthropic.claude-3-5-sonnet-20240620-v1:0",
      "us.anthropic.claude-3-7-sonnet-20250219-v1:0",
      "meta.llama3-2-90b-instruct-v1:0",
      "us.deepseek.r1-v1:0",
      "qwen.qwen3-32b-v1:0",
      "minimax.m1-v1:0",
      "writer.palmyra-x5-v1:0",
      "us-gov.anthropic.claude-3-5-sonnet-20240620-v1:0",
    ]) {
      expect(resolveFormat(mid), mid).toBe("bedrock");
    }
  });

  it("unknown target fails loudly with the escape hatch", () => {
    expect(() => resolveFormat("totally-unknown-llm")).toThrowError(/openai/i);
  });

  it("prototype-chain names are unknown targets, not resolutions", () => {
    // `in` on an object literal sees Object.prototype, so "toString" used to
    // "resolve" to undefined and crash downstream. Object.hasOwn fixed it.
    for (const name of ["toString", "constructor", "hasOwnProperty"]) {
      expect(() => resolveFormat(name)).toThrowError(/Unknown provider/);
    }
  });
});

describe("executable function", () => {
  it("has the shape frameworks introspect", () => {
    const fn = recallToolFunction();
    expect(fn.name).toBe(TOOL_NAME);
    expect(fn.length).toBe(1);
  });

  it("degrades to a sentence outside a handler", async () => {
    const out = await recallToolFunction()("seating preference");
    expect(out).toContain("not available");
  });
});


describe("model namespace", () => {
  it("enum values and registry keys can never drift", () => {
    expect(new Set(Object.values(model))).toEqual(new Set(Object.keys(PROVIDER_FORMATS)));
  });

  it("members feed recallTool directly", () => {
    expect((recallTool(model.deepseek) as any).type).toBe("function");
    expect((recallTool(model.claude) as any).input_schema).toBe(PARAMETERS_SCHEMA);
  });
});

describe("cross-language parity", () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const PY = readFileSync(join(here, "../../src/gjallar/tool_formats.py"), "utf-8");

  /**
   * Join a Python implicit-concatenation block into the string it evaluates to:
   *
   *     NAME = (
   *         "part one "
   *         "part two"
   *     )
   *
   * These literals contain apostrophes but never a double quote, so scanning
   * for `"..."` runs is exact. A miss throws rather than returning "" — a
   * silent empty extraction would be the one way this check could go green
   * while proving nothing.
   */
  const pyJoinedString = (name: string): string => {
    const block = PY.match(new RegExp(String.raw`^${name} = \(([\s\S]*?)\n\)`, "m"))?.[1];
    if (block === undefined) throw new Error(`${name} not found in tool_formats.py`);
    const parts = [...block.matchAll(/"([^"]*)"/g)].map((m) => m[1]);
    if (parts.length === 0) throw new Error(`${name} matched but held no string literals`);
    return parts.join("");
  };

  it("tool name is the same literal in both builds", () => {
    // The wire name developers branch on, and the name frameworks register
    // when they ingest recallToolFunction() / recall_tool_function(). A
    // one-sided rename would ship two different tools under one documented name.
    const pyName = PY.match(/^TOOL_NAME = "([^"]+)"/m)?.[1];
    expect(pyName, "TOOL_NAME not found in tool_formats.py").toBeDefined();
    expect(pyName).toBe(TOOL_NAME);
  });

  it("tool description is the same prose in both builds", () => {
    // tool_formats.py calls this "the load-bearing part" — it is what makes a
    // model call the tool at the right moments and skip it for things already
    // in the current conversation. Each suite separately asserts its own copy
    // keeps three phrases; only this pins the two copies to each other.
    expect(pyJoinedString("TOOL_DESCRIPTION")).toBe(TOOL_DESCRIPTION);
  });

  it("parameter schema is the same JSON in both builds", () => {
    // The envelopes legitimately differ (Python emits snake_case
    // function_declarations for the Python google-genai SDK, TypeScript emits
    // camelCase for the JS one), so whole-envelope equality is the WRONG
    // invariant. What both builds must hand the model identically is the
    // schema embedded inside every envelope.
    const block = PY.match(/^PARAMETERS_SCHEMA: dict\[str, Any\] = (\{[\s\S]*?\n\})/m)?.[1];
    if (block === undefined) throw new Error("PARAMETERS_SCHEMA not found in tool_formats.py");
    const json = block
      // Python permits the trailing comma JSON forbids. Stripped BEFORE the
      // description is substituted in, so free prose is never rewritten.
      .replace(/,(\s*[}\]])/g, "$1")
      .replace("_QUERY_DESCRIPTION", JSON.stringify(pyJoinedString("_QUERY_DESCRIPTION")));
    // JSON.parse throwing IS the guard here: a mis-extraction fails the test
    // loudly instead of comparing two things that happen to both be empty.
    expect(JSON.parse(json)).toEqual(PARAMETERS_SCHEMA);
  });

  it("registry equals the Python module's, key for key", () => {
    const block = PY.match(/PROVIDER_FORMATS: dict\[str, str\] = \{([\s\S]*?)\n\}/)?.[1] ?? "";
    const pyReg: Record<string, string> = {};
    for (const m of block.matchAll(/"([\w.-]+)":\s*"([\w-]+)"/g)) pyReg[m[1]!] = m[2]!;
    expect(Object.keys(pyReg).length).toBeGreaterThan(30); // the regex actually matched
    expect(pyReg).toEqual(PROVIDER_FORMATS);
  });
});
