// Cross-language check fixture: a STRICT-mode gjallar-sdk (npm) agent.
//
// Spawned by cross_check.py. Reads the trusted issuer public key (base64url,
// raw 32 bytes) from $GJALLAR_XCHECK_PUBKEY and injects it through the
// pipeline's resolver seam (the network DID fetch is unit-tested separately
// in tests/signing.test.ts — this fixture pins the key so the check runs
// offline). Prints ONE JSON line {port, card} once listening, then serves
// until killed.
//
// The handler refuses a message ending in "REFUSE" with the HarnessReject
// described by $GJALLAR_XCHECK_REFUSAL (JSON: httpStatus, rpcCode, reason,
// what, why, fix) and answers a message ending in "BLANK" with
// $GJALLAR_XCHECK_BLANK. $GJALLAR_XCHECK_RATE, when set, is the rate limit.
//
// Rotation mode ($GJALLAR_XCHECK_DID_A and $GJALLAR_XCHECK_DID_B, two
// did.json documents): no key is injected. The issuer's did.json is served
// offline, DID_A on the first fetch and DID_B on every later one, and the
// handler answers how many times it was fetched.
import { buildAgent } from "../dist/simple.js";
import { composePipeline } from "../dist/harness/pipeline.js";
import { HarnessReject } from "../dist/harness/errors.js";
import { createGjallarApp } from "../dist/server.js";

const PUBLIC_URL = "https://cross.example.com";
// What a TLS-terminating proxy actually hands the app. Passing this as the
// card's baseUrl — rather than PUBLIC_URL — is what makes the cross-check
// exercise the publicUrl override. Handing in PUBLIC_URL made both branches
// return the same card, so a broken override on either side passed green.
const PROXY_BASE_URL = "http://10.0.0.7:8080";

const env = process.env;
const rotation = env.GJALLAR_XCHECK_DID_A !== undefined;

function required(name) {
  const value = env[name];
  if (value === undefined) {
    console.error(`${name} not set`);
    process.exit(2);
  }
  return value;
}

let didFetches = 0;

/**
 * Serve the issuer's did.json from `docs` instead of the network, and fetch
 * it once now. That first fetch is dated one refresh interval in the past
 * (a fake clock), so the first proof refused for a key reason may re-fetch
 * it at once, with no wait on the wall clock.
 */
async function serveIssuerDidOffline(issuerDid, docs) {
  // Imported here, so the other modes still start on a build without them.
  const { ISSUER_REFRESH_MIN_INTERVAL_S, didWebToUrl, resolveIssuerKeys } = await import(
    "../dist/signing.js"
  );
  const url = didWebToUrl(issuerDid);
  globalThis.fetch = async (requested) => {
    if (requested !== url) throw new Error(`offline fixture: no route to ${requested}`);
    didFetches += 1;
    return new Response(docs[Math.min(didFetches, docs.length) - 1]);
  };
  await resolveIssuerKeys(issuerDid, { clock: () => -ISSUER_REFRESH_MIN_INTERVAL_S });
}

function echoHandler() {
  const refusal = JSON.parse(required("GJALLAR_XCHECK_REFUSAL"));
  const blank = required("GJALLAR_XCHECK_BLANK");
  // `ctx.contextId`, not `ctx.id`: `Session.id` became `AgentContext.context_id`
  // in 0.17.0 and this fixture kept reading the old name, so `ctx=undefined`
  // went onto the wire and the "contextId parsed" check has been red ever
  // since. Both SDKs' AgentContext docstrings named `.id` too until 0.23.0 —
  // same stale name, one of the places it had reached live code.
  return (message, ctx) => {
    if (message.endsWith("REFUSE")) throw new HarnessReject(refusal);
    if (message.endsWith("BLANK")) return blank;
    return `ctx=${ctx.contextId}|task=${ctx.taskId}|msg=${message}`;
  };
}

const agent = buildAgent({
  name: "Cross Probe",
  capabilities: ["reservations", { id: "menu", name: "Menu" }],
  industry: "restaurant",
  // Transport-only echo fixture: do not echo model instructions as task output.
  autoNeeds: false,
  handler: rotation ? () => `did_fetches=${didFetches}` : echoHandler(),
  evalLlm: () => "EVAL_HANDLER",
  publicUrl: PUBLIC_URL, // signature_mode auto -> strict
  ...(env.GJALLAR_XCHECK_RATE !== undefined ? { rateLimit: env.GJALLAR_XCHECK_RATE } : {}),
});

if (rotation) {
  await serveIssuerDidOffline(agent.harnessConfig.issuerDid, [
    env.GJALLAR_XCHECK_DID_A,
    required("GJALLAR_XCHECK_DID_B"),
  ]);
} else {
  const pubB64 = required("GJALLAR_XCHECK_PUBKEY");
  const pad = "=".repeat((4 - (pubB64.length % 4)) % 4);
  const issuerKey = Buffer.from(pubB64 + pad, "base64url");
  // Pre-set the lazy pipeline with the pinned issuer key (same wiring as
  // agent.pipeline() would build, resolver injected).
  agent.harnessPipeline = composePipeline(agent, agent.harnessConfig, {
    resolveIssuerKey: async () => issuerKey,
  });
}

const app = createGjallarApp(agent);
const server = app.listen(0, "127.0.0.1");
server.on("listening", () => {
  const { port } = server.address();
  console.log(
    JSON.stringify({ port, card: agent.getCard(PROXY_BASE_URL) }),
  );
});
