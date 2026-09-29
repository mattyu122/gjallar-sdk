/**
 * The operator's agent import — mirror of the guards in the Python suite's
 * `tests/test_adapter_templates.py`.
 *
 * A live `myAgent` import is an edit the file will not start without, so a
 * template may carry one only where the generated file uses the agent on a
 * task. Python's bedrock, custom and claude-agent-sdk scaffolds each imported
 * one and never read it. Conversely, a file that reads `myAgent` must import it
 * live, so it stops at start-up on `YOUR_MODULE` instead of failing its first
 * task with `ReferenceError: myAgent is not defined`: `live: false`, custom's,
 * is right only where nothing reads it.
 *
 * Checked on the parsed file, not its text: comments mention `myAgent` too.
 * Python's third guard, one import block per framework, has no twin here:
 * every `AdapterSpec` must declare its own `agentImport`, so there is nothing
 * to fall through to.
 */

import ts from "typescript";
import { describe, expect, it } from "vitest";

import { SUPPORTED_FRAMEWORKS, renderAdapter } from "../src/adapters.js";
import type { FrameworkId } from "../src/adapters.js";

const ctx = {
  name: "Bella",
  description: "An agent",
  industry: "restaurant",
  capabilities: ["reservations"],
};

function scaffold(framework: FrameworkId, lang: "js" | "ts"): ts.SourceFile {
  return ts.createSourceFile(
    `gjallar_deploy.${lang}`,
    renderAdapter(framework, { ...ctx, lang }),
    ts.ScriptTarget.Latest,
    true,
  );
}

/** Whether a live import binds `myAgent`; a commented-out one is not in the tree. */
function importsMyAgent(file: ts.SourceFile): boolean {
  return file.statements.some((stmt) => {
    if (!ts.isImportDeclaration(stmt) || stmt.importClause === undefined) return false;
    const { name, namedBindings } = stmt.importClause;
    if (name?.text === "myAgent") return true;
    return (
      namedBindings !== undefined &&
      ts.isNamedImports(namedBindings) &&
      namedBindings.elements.some((element) => element.name.text === "myAgent")
    );
  });
}

/** The top-level function reading `myAgent`, or `"<module>"` for any other statement. */
function whereMyAgentIsRead(file: ts.SourceFile): Set<string> {
  const where = new Set<string>();
  for (const stmt of file.statements) {
    if (ts.isImportDeclaration(stmt)) continue;
    const label = ts.isFunctionDeclaration(stmt) && stmt.name ? stmt.name.text : "<module>";
    const visit = (node: ts.Node): void => {
      if (ts.isIdentifier(node) && node.text === "myAgent") where.add(label);
      ts.forEachChild(node, visit);
    };
    visit(stmt);
  }
  return where;
}

describe.each(["js", "ts"] as const)("%s scaffolds", (lang) => {
  it.each(SUPPORTED_FRAMEWORKS)("%s: the agent the operator imports is the one tasks run on", (framework) => {
    // `ask()` answers Gjallar's self-evaluation, never a task.
    const file = scaffold(framework, lang);
    if (!importsMyAgent(file)) return;
    const onTasks = [...whereMyAgentIsRead(file)].filter((where) => where !== "ask");
    expect(onTasks, `${framework} imports myAgent but no task ever reaches it`).not.toEqual([]);
  });

  it.each(SUPPORTED_FRAMEWORKS)("%s: a scaffold that reads the agent imports it", (framework) => {
    const file = scaffold(framework, lang);
    if (whereMyAgentIsRead(file).size === 0) return;
    expect(importsMyAgent(file), `${framework} reads myAgent but never imports it`).toBe(true);
  });
});
