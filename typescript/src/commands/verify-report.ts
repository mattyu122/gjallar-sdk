/**
 * What `gjallar verify` prints once its checks have run: the summary line, the
 * "Not tested" note, the hint for an agent that is not running, and the
 * "ready to publish" footer. Port of the end of `cmd_verify` in the Python
 * SDK's `_verify_cmd.py`; the checks themselves, and the decision of which of
 * these to print, live in `verify.ts`.
 */

import { print, shellQuote, urlPort } from "../cli-shared.js";
import { cardUrl } from "./card-choice.js";

/** One check's outcome, as it was printed. */
export type CheckResult = [status: string, name: string, detail: string];

/**
 * The run's last line. The verdict word comes first: the last line of a long
 * run is the one a tired reader actually sees, and a bare tally makes them do
 * arithmetic to find out whether they are in trouble.
 */
export function summaryLine(results: readonly CheckResult[]): string {
  const count = (status: string): number => results.filter(([s]) => s === status).length;
  const [nPass, nWarn, nFail, nSkip] = [count("PASS"), count("WARN"), count("FAIL"), count("SKIP")];
  const verdict = nFail ? "PROBLEMS FOUND" : nWarn ? "worth a look" : "no problems found";
  let counts = `${nPass} ok`;
  if (nSkip) counts += `, ${nSkip} not tested`;
  if (nWarn) counts += `, ${nWarn} worth a look`;
  return `verify: ${verdict} · ${counts}, ${nFail} failed`;
}

/** Said when the agent's own gate kept verify from its handler: the right
 * setting for a deployed agent, and also why nothing above proves the handler
 * answers. */
export function printNotTestedNote(): void {
  print();
  print("  Not tested: your agent accepts only calls signed by the Gjallar");
  print("  network, and this command has no signing key — so our message");
  print("  never reached your handler. That is the correct setting for a");
  print("  deployed agent. But nothing above tells you whether your handler");
  print("  actually answers; do not read the ok's as if it did.");
  print();
  print("  To prove that yourself, run the same build with no public URL,");
  print("  which leaves the signature requirement off:");
  print("    PORT=8088 node gjallar_deploy.js");
  print("    gjallar verify http://localhost:8088");
}

/**
 * Said when the card fetch and the real-message check BOTH failed: the
 * operator's agent almost certainly isn't running at the URL they passed, so
 * print an actionable hint instead of leaving them to puzzle out the trace.
 *
 * Distinguishes "nothing on port" (fetch failure) from "wrong server on port"
 * (a real HTTP 404 with an HTML body — a process IS there, it just isn't the
 * agent), because the fixes differ: start the agent vs. find and kill the
 * squatter first.
 */
export function printAgentNotRunningHint(base: string, html404Seen: readonly boolean[]): void {
  print();
  const baseQ = shellQuote(base);
  // The port as written in the URL; none (or 0) shows the usual one.
  const displayPort = urlPort(base) || 8080;

  if (html404Seen.some(Boolean)) {
    print(`  hint: a process IS listening at ${base}, but it's NOT your agent.`);
    print("        every check got HTTP 404 with an HTML body — that's a");
    print("        web server / proxy / stale dev server, not a Gjallar agent.");
    print();
    print("        find the squatter and kill it (or use a different port):");
    print(`          lsof -i :${displayPort}                # what's on the port?`);
    print("          kill <pid>                   # stop the squatter");
    print("          # then in your agent's directory:");
    print("          node gjallar_deploy.js");
    print();
    print("        prefer to use a different port for your agent?");
    print("          PORT=8081 node gjallar_deploy.js      # in agent terminal");
    print("          gjallar verify http://localhost:8081  # in this terminal");
  } else {
    print(`  hint: nothing Gjallar-shaped is responding at ${base}.`);
    print("        your agent runs as a long-lived foreground process — if");
    print("        you closed that terminal or Ctrl-C'd it, the agent died.");
    print();
    print("        in your agent's project directory, open a SECOND terminal");
    print("        and start it there (leave it running):");
    print("          node gjallar_deploy.js       # or node main.js");
    print();
    print("        single-terminal alternative (background the process):");
    print("          node gjallar_deploy.js > /tmp/agent.log 2>&1 &");
    print(`          sleep 2 && gjallar verify ${baseQ}`);
  }
}

/** Hand back the card URL in the shape the publish form wants, and the base
 * URL the publish command wants. The card URL is the one `gjallar publish`
 * would submit: the standard A2A card when check 6 passed, gjallar.json
 * otherwise (`card-choice.ts`). */
export function printReadyToPublish(base: string, a2aCardComplete: boolean): void {
  print();
  print("  ready to publish");
  print();
  print("    paste this card URL at https://gjallarai.com/connect");
  print(`      ${cardUrl(base, a2aCardComplete)}`);
  print();
  print("    or from this terminal — note this puts you live:");
  print(`      gjallar publish ${shellQuote(base)} --email you@example.com`);
  print();
  print("    (the form wants the card URL above; the command wants the");
  print("     base URL — they are deliberately different)");
}
