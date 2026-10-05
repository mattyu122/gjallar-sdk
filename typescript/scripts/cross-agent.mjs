// Cross-language check fixture: a STRICT-mode gjallar-sdk (npm) agent.
//
// Spawned by cross_check.py. Reads the trusted issuer public key (base64url,
// raw 32 bytes) from $GJALLAR_XCHECK_PUBKEY and injects it through the
// pipeline's resolver seam (the network DID fetch is unit-tested separately
// in tests/signing.test.ts — this fixture pins the key so the check runs
// offline). Prints ONE JSON line {port, card} once listening, then serves
// until killed.
import { buildAgent } from "../dist/simple.js";
import { composePipeline } from "../dist/harness/pipeline.js";
import { createGjallarApp } from "../dist/server.js";

const PUBLIC_URL = "https://cross.example.com";
// What a TLS-terminating proxy actually hands the app. Passing this as the
// card's baseUrl — rather than PUBLIC_URL — is what makes the cross-check
// exercise the publicUrl override. Handing in PUBLIC_URL made both branches
// return the same card, so a broken override on either side passed green.
const PROXY_BASE_URL = "http://10.0.0.7:8080";

const pubB64 = process.env.GJALLAR_XCHECK_PUBKEY;
if (!pubB64) {
  console.error("GJALLAR_XCHECK_PUBKEY not set");
  process.exit(2);
}
const pad = "=".repeat((4 - (pubB64.length % 4)) % 4);
const issuerKey = Buffer.from(pubB64 + pad, "base64url");

const agent = buildAgent({
  name: "Cross Probe",
  capabilities: ["reservations", { id: "menu", name: "Menu" }],
  industry: "restaurant",
  // Transport-only echo fixture: do not echo model instructions as task output.
  autoNeeds: false,
  // `ctx.contextId`, not `ctx.id`: `Session.id` became `AgentContext.context_id`
  // in 0.17.0 and this fixture kept reading the old name, so `ctx=undefined`
  // went onto the wire and the "contextId parsed" check has been red ever
  // since. Both SDKs' AgentContext docstrings named `.id` too until 0.23.0 —
  // same stale name, one of the places it had reached live code.
  handler: (message, ctx) => `ctx=${ctx.contextId}|task=${ctx.taskId}|msg=${message}`,
  evalLlm: () => "EVAL_HANDLER",
  publicUrl: PUBLIC_URL, // signature_mode auto -> strict
});

// Pre-set the lazy pipeline with the pinned issuer key (same wiring as
// agent.pipeline() would build, resolver injected).
agent.harnessPipeline = composePipeline(agent, agent.harnessConfig, {
  resolveIssuerKey: async () => issuerKey,
});

const app = createGjallarApp(agent);
const server = app.listen(0, "127.0.0.1");
server.on("listening", () => {
  const { port } = server.address();
  console.log(
    JSON.stringify({ port, card: agent.getCard(PROXY_BASE_URL) }),
  );
});
