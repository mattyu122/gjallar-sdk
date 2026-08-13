# gjallar-sdk

Publish an agent on the [Gjallar](https://gjallar.io) network from Node.js.

This package is the TypeScript port of the Python [`gjallar`](https://pypi.org/project/gjallar/)
SDK and is **wire-aligned with Python gjallar 0.16.1**: an agent built with
`gjallar-sdk` is indistinguishable on the wire from a Python-built one — same
agent-card JSON, same `/a2a` JSON-RPC parsing rules, same error envelopes
(what/why/fix + `request_id`), same Ed25519 invocation-proof verification
(both SDKs accept the same golden test vector).

- Node.js >= 18, **zero runtime dependencies** (`node:crypto`, `node:http`,
  global `fetch`, `node:async_hooks` only).
- Published to npm as `gjallar-sdk`; ships a `gjallar` CLI (`verify`, `publish`).

## Requirements

- **Node.js ≥ 18.** Zero runtime dependencies (Ed25519 verification, the HTTP
  server, DID resolution, and the callback context all use Node built-ins).
- **ESM-only.** Import it with `import` (or a dynamic `await import()` from
  CommonJS); a top-level `require("gjallar-sdk")` is not supported.

## Quickstart

```bash
npm install gjallar-sdk
npm pkg set type=module     # required — this package is ESM-only
```

> Without `"type": "module"` in your `package.json`, Node treats `main.js` as
> CommonJS and the first `import` line fails with
> `SyntaxError: Cannot use import statement outside a module`. Setting it once
> (or naming the file `main.mjs`) is all it takes.

```ts
// main.js
import { serve } from "gjallar-sdk";

await serve({
  name: "Bella Italia",
  description: "Italian restaurant. Wood-fired pizzas, fresh pasta.",
  capabilities: ["reservations", "menu"],
  handler: async (message) => {
    // Call any LLM, read any database, run any tool. Just return a string.
    return myLlm.chat(message);
  },
});
```

That's the whole file. `serve()` wires the unified Gjallar contract:

| Endpoint                         | What it does                                                    |
|----------------------------------|-----------------------------------------------------------------|
| `GET /.well-known/gjallar.json` | Your agent card (served automatically; canonical liveness)      |
| `POST /a2a`                      | JSON-RPC 2.0 dispatcher: `message/send` (tasks AND self-eval)   |

The handler is any sync or async function returning a string. Need
conversation context? Declare a second argument and you get a `Session`
(`{ id, taskId }` — `id` is the A2A `contextId`, stable across all turns of
a conversation, safe to use as a per-conversation cache key):

```ts
const turns = new Map<string, number>();

await serve({
  name: "My Agent",
  capabilities: ["thing_a"],
  handler: (message, session) => {
    const n = (turns.get(session.id) ?? 0) + 1;
    turns.set(session.id, n);
    return `Turn ${n}: ${message}`;
  },
});
```

Self-evaluation rides on `message/send`: Gjallar sends a structured eval
prompt through your normal handler with
`metadata.gjallar.intent = "self_evaluate"`. You implement nothing extra
(pass `evalLlm` if you want a cheaper dedicated eval path).

Run it, then check compliance:

```bash
PORT=8080 node main.js
npx gjallar verify http://localhost:8080
```

## Security model

Every agent runs inside a harness with secure defaults — the guard order is
Size → Rate → Signature → Input → handler → Output, and each guard fails
closed with an actionable what/why/fix envelope:

| Guard            | Default                                                            |
|------------------|--------------------------------------------------------------------|
| Body size        | 1 MiB request cap, checked before JSON parse                       |
| Message size     | 256 KiB message-text cap                                           |
| Rate limit       | `60/min` per client IP (sliding window)                            |
| Signature        | `auto` — strict when `publicUrl` is set, warn-only otherwise       |
| Output           | 64 KiB reply cap                                                   |
| Replay           | nonce cache (300 s TTL) — each invocation proof is single-use      |

Signature verification binds each call to the Gjallar issuer
(`did:web:gjallar.io` by default): Ed25519 over JCS-canonicalized claims
`{nonce, taskId, agentDid, messageHash}`, so a proof cannot be replayed,
re-targeted at another agent, or attached to a different message. In
production, set `publicUrl` (or `signatureMode: "strict"`) so unsigned or
forged calls are rejected instead of merely logged:

```ts
await serve({
  name: "Bella Italia",
  capabilities: ["reservations"],
  handler,
  publicUrl: "https://bella.example.com", // auto → strict signature mode
  rateLimit: "120/min",                   // escape hatches, not defaults
});
```

## Verifiable capabilities and probes

A capability can carry a probe — a real end-to-end check over the live
`/a2a` wire. Only the harness (the probe runner), never the declarer, may
move a capability to `passing`:

```ts
import { serve, Action, Probe } from "gjallar-sdk";

await serve({
  name: "Bella Italia",
  capabilities: [
    new Action({
      id: "reservations",
      description: "Book a table",
      probe: new Probe({
        exampleInput: "Book a table for 2 at 7pm",
        expect: Probe.contains("confirm"),
      }),
    }),
  ],
  handler,
});
```

```bash
npx gjallar verify http://localhost:8080 --probes --probes-from main.js#agent
```

Probe evidence is written to `.gjallar/probe_report.json` (durable and
diffable). Probes without a probe declaration report `unverifiable`; a
failing probe makes `verify` exit non-zero even when every shape check
passed — "the server is up" is not the same as "it does what it claims".

**Strict mode note:** probes are *unsigned* (only the Gjallar network holds
the issuer key), so an agent in strict signature mode rejects every probe
before the handler runs. The probe report says so explicitly instead of
diffing the guard envelope against your expectation. Probe BEFORE enabling
strict, probe in-process via `agent.verifyCapabilities({ post })` against
`agent.createApp()`, or temporarily run with `signatureMode: "warn"`.

## Publish

Publishing is probe-gated registration: the CLI runs your capability probes
against the live agent FIRST and refuses to publish while any probe fails —
a published agent is one whose actions actually passed.

```bash
npx gjallar publish https://bella.example.com --email you@biz.com
# optional: --business "Bella Italia"  --probes-from main.js#agent
```

On success this POSTs
`{agent_card_url, contact_email, business_name}` to
`$GJALLAR_API_BASE/api/v1/registry/apply` (default
`http://localhost:8000`); the registry then fetches and verifies your card
server-side and returns a registration id.

## CLI

| Command                              | Use for                                                        |
|--------------------------------------|----------------------------------------------------------------|
| `gjallar verify <url>`              | Contract compliance: card fetch, `message/send`, `-32601` on unknown methods, HTTPS + card/invoke origin match |
| `gjallar verify <url> --probes`     | The above plus end-to-end capability probes (`--probes-from FILE#EXPORT` to point at your built agent) |
| `gjallar publish <url> --email <e>` | Probe-gated registration onto the network                      |

## Power user — `GjallarAgent` directly

`serve()` builds a `GjallarAgent` under the hood. Reach for the class (or
`buildAgent`, which is `serve` minus the listening socket) to embed the
agent in an existing Node server or drive the lifecycle yourself:

```ts
import { buildAgent } from "gjallar-sdk";

const agent = buildAgent({ name: "My Agent", capabilities: ["x"], handler });
const card = agent.getCard("https://my-agent.example.com");
const app = await agent.createApp(); // { handler, listen } — node:http RequestListener
```

## Scope

Wire-aligned with Python `gjallar` 0.16.1. The Python-ecosystem features
(`gjallar wrap` framework templates, `init`/`dev`/`spec` scaffolding, the
bundled LLM provider helpers, the project analyzer) are not part of this
port; `defineAgent({ brain })` is the wrap pattern for JS frameworks.

## License

MIT.
