/**
 * What the adapter templates' handlers run — mirror of the Python suite's
 * `tests/test_adapter_templates.py`, for the properties both SDKs must share.
 *
 * claude-agent-sdk: Python's template had the operator import their
 * `ClaudeAgentOptions` and then called `query(prompt=message)` without it, so
 * every request ran a default Claude Code session. This side always passed
 * `options: myAgent`; these tests lock it the way the Python ones do, on the
 * parsed file rather than its text.
 */

import ts from "typescript";
import { describe, expect, it } from "vitest";

import { renderAdapter, renderAgentImportBlock } from "../src/adapters.js";

/** Every `name(...)` call at or under `node`. */
function callsTo(node: ts.Node, name: string): ts.CallExpression[] {
  const found: ts.CallExpression[] = [];
  const visit = (n: ts.Node): void => {
    if (ts.isCallExpression(n) && ts.isIdentifier(n.expression) && n.expression.text === name) {
      found.push(n);
    }
    ts.forEachChild(n, visit);
  };
  visit(node);
  return found;
}

/** What `call` is handed for `key` in its object-literal argument, if anything. */
function argument(call: ts.CallExpression, key: string): ts.Expression | undefined {
  const [arg] = call.arguments;
  if (arg === undefined || !ts.isObjectLiteralExpression(arg)) return undefined;
  for (const prop of arg.properties) {
    if (prop.name === undefined || !ts.isIdentifier(prop.name) || prop.name.text !== key) continue;
    if (ts.isPropertyAssignment(prop)) return prop.initializer;
    if (ts.isShorthandPropertyAssignment(prop)) return prop.name;
  }
  return undefined;
}

/** Whether the identifier `name` appears at or under `node`. */
function mentions(node: ts.Node, name: string): boolean {
  if (ts.isIdentifier(node) && node.text === name) return true;
  return ts.forEachChild(node, (child) => mentions(child, name) || undefined) ?? false;
}

describe("claude-agent-sdk", () => {
  const ctx = {
    name: "Bella",
    description: "An agent",
    industry: "restaurant",
    capabilities: ["reservations"],
  };

  it.each(["js", "ts"] as const)("%s: the brain runs the operator's options", (lang) => {
    // A Claude Agent SDK agent is its Options object: system prompt, tools,
    // MCP servers, model. As in the Python test, only the brain's query() is
    // checked, and `myAgent` has to reach its `options`, not be all of it.
    const file = ts.createSourceFile(
      `gjallar_deploy.${lang}`,
      renderAdapter("claude-agent-sdk", { ...ctx, lang }),
      ts.ScriptTarget.Latest,
      true,
    );
    const [define] = callsTo(file, "defineAgent");
    const brain = define === undefined ? undefined : argument(define, "brain");
    const handler = file.statements.find(
      (node): node is ts.FunctionDeclaration =>
        ts.isFunctionDeclaration(node) && node.name?.text === brain?.getText(),
    );
    const queries = handler === undefined ? [] : callsTo(handler, "query");
    expect(queries).toHaveLength(1);
    const options = argument(queries[0]!, "options");
    expect(
      options !== undefined && mentions(options, "myAgent"),
      `the brain runs a default session: ${queries[0]!.getText()}`,
    ).toBe(true);
  });

  it("the import TODO asks for its options", () => {
    expect(renderAgentImportBlock("claude-agent-sdk", "js")).toContain("Claude Agent SDK options");
  });
});
