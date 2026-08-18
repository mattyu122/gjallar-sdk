/**
 * Twin of tests/test_tool_formats.py — same invariants, same boundaries,
 * same single-source-of-truth property. The cross-language check at the
 * bottom reads the PYTHON module off disk and pins both registries equal,
 * so the two languages cannot drift without a red build.
 */

import { describe, expect, it } from "vitest";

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
  it("registry equals the Python module's, key for key", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const py = readFileSync(join(here, "../../src/gjallar/tool_formats.py"), "utf-8");
    const block = py.match(/PROVIDER_FORMATS: dict\[str, str\] = \{([\s\S]*?)\n\}/)?.[1] ?? "";
    const pyReg: Record<string, string> = {};
    for (const m of block.matchAll(/"([\w.-]+)":\s*"([\w-]+)"/g)) pyReg[m[1]!] = m[2]!;
    expect(Object.keys(pyReg).length).toBeGreaterThan(30); // the regex actually matched
    expect(pyReg).toEqual(PROVIDER_FORMATS);
  });
});
