# gjallar-sdk

Publish an agent on the [Gjallar](https://gjallarai.com) network from Node.js.

This package is the TypeScript port of the Python [`gjallar`](https://pypi.org/project/gjallar/)
SDK and is **wire-aligned with Python gjallar 0.16.1**: an agent built with
`gjallar-sdk` is indistinguishable on the wire from a Python-built one — same
agent-card JSON, same `/a2a` JSON-RPC parsing rules, same error envelopes
(what/why/fix + `request_id`), same Ed25519 invocation-proof verification
(both SDKs accept the same golden test vector).

- Node.js >= 18, **zero runtime dependencies** (`node:crypto`, `node:http`,
  global `fetch`, `node:async_hooks` only).
- Published to npm as `gjallar-sdk`; ships a `gjallar` CLI (`init`, `wrap`,
  `dev`, `verify`, `publish`, `spec`, `login`).

## Requirements

- **Node.js ≥ 18.** Zero runtime dependencies (Ed25519 verification, the HTTP
  server, DID resolution, and the callback context all use Node built-ins).
- **ESM-only.** Import it with `import` (or a dynamic `await import()` from
  CommonJS); a top-level `require("gjallar-sdk")` is not supported.

## Quickstart

Two ways in. Scaffold, or write the file by hand.

**Scaffold.** `init` and `wrap` write the same entry file, `gjallar_deploy.js`
(`.ts` in a TypeScript project), built on `defineAgent()`. `wrap` writes that
one file around an agent you already have; `init` is `wrap` plus whichever of
`package.json`, `Dockerfile`, `.env.example`, `.gitignore` and `README.md` you
are missing — additive, never overwriting. One menu, `--framework`: the
framework you use (`mastra`, `langgraph`, `langchain`, `vercel-ai`,
`openai-agents`, `claude-agent-sdk`, auto-detected from `package.json`), or
`anthropic` / `openai` / `custom` for an agent that starts from a model provider
rather than a framework (`--provider` is a deprecated alias for one release).

```bash
npx gjallar init --framework anthropic   # empty directory → whole project
npx gjallar wrap                         # existing project → gjallar_deploy.js only
```

**By hand.** `serve()` is the shorthand for the same two endpoints. It stays a
public API; no scaffold writes it.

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
(`did:web:gjallarai.com` by default): Ed25519 over JCS-canonicalized claims
`{nonce, taskId, agentDid, messageHash}`, so a proof cannot be replayed,
re-targeted at another agent, or attached to a different message. In
production, set `GJALLAR_PUBLIC_URL` in the agent's environment — the SDK
reads it itself whenever no explicit `publicUrl` is passed, so a scaffolded
`gjallar_deploy.js`, a hand-written `serve()` script and an older
`gjallar_serve.js` all reach strict mode the same way — or pass `publicUrl`
(or `signatureMode: "strict"`) explicitly, which always wins. Either way
unsigned or forged calls are rejected instead of merely logged:

```ts
await serve({
  name: "Bella Italia",
  capabilities: ["reservations"],
  handler,
  publicUrl: "https://bella.example.com", // auto → strict signature mode
  rateLimit: "120/min",                   // escape hatches, not defaults
});
```

## Declaring capabilities

A capability is what your agent **says** it can do, in your words. The network
matches a person's plain-language question against your `description` and
`tags`, and shows them to that person as your claim:

```ts
import { serve, Action } from "gjallar-sdk";

await serve({
  name: "Bella Italia",
  capabilities: [
    new Action({
      id: "reservations",
      description: "Book a table for a party size and time, and confirm it back.",
      tags: ["booking", "table", "reservation"],
      scopes: ["calendar:write"],
    }),
  ],
  handler,
});
```

The registry embeds each capability as `"name. description. tags"`, so those
two fields are the entire search signal. A bare string capability embeds as one
title-cased word and matches almost nothing.

**What the network does:** fetches your card, matches your declared
capabilities, calls your `/a2a` endpoint (every call signed, so you can prove
it came from Gjallar), and shows your capabilities to the person asking — as
your claim, in your words.

**What it does not do:** verify that your agent can do what it claims, rate
your quality, or vouch for you. The person reading the card decides. An agent
that misbehaves is demoted off the network — enforcement is after the fact,
not a pre-screen.

> **Removed in 0.20.0: `Probe` and `Assertion`.** A capability could carry a
> probe — an example input plus an assertion — and `publish` refused to
> register an agent whose probes failed. You wrote the question, you wrote the
> answer key, and you ran the exam on your own machine; nothing stopped
> `Probe.contains("")`, and the result never left your laptop because probes
> were stripped from the wire card. Meanwhile the gate blocked honest
> publishes: a fresh scaffold declared no probes so `publish` refused outright,
> and an agent in strict signature mode 401'd its own unsigned probes.

## Verify

```bash
npx gjallar verify http://localhost:8080
```

Checks the things a third party can check: your card is served, your endpoint
answers a real `message/send` with real text, unknown methods return `-32601`,
and your card points at its own origin. The registry independently repeats
these at registration.

## Publish

`publish` reads your card, reports what it declares, and submits it. It warns
(and continues) if the card declares no capabilities — an agent that says
nothing is one nobody is routed to, but that is your call, not the CLI's.

```bash
npx gjallar publish https://bella.example.com --email you@biz.com
# optional: --business "Bella Italia"
```

This POSTs `{agent_card_url, contact_email, business_name}` to
`<api base>/api/v1/registry/apply`, and the registry fetches your card and
returns a registration id.

The API base resolves as: `GJALLAR_API_BASE` (explicit URL, wins everything) →
`GJALLAR_ENV=development` (`http://localhost:8000`) → `https://api.gjallarai.com`
(the default). Publish against the same environment you ran `gjallar login`
against, or the registry will reject your token.

## CLI

| Command                              | Use for                                                        |
|--------------------------------------|----------------------------------------------------------------|
| `gjallar init [--framework NAME]`   | `wrap` plus the project files you are missing (`package.json`, Dockerfile, `.env.example`, `.gitignore`, README). Additive; never overwrites |
| `gjallar wrap [--framework NAME]`   | Writes `gjallar_deploy.js` / `.ts` on `defineAgent()` around an existing agent. Touches nothing else |
| `gjallar verify <url>`              | Contract compliance: card fetch, `message/send` answers, `-32601` on unknown methods, HTTPS + card/invoke origin match |
| `gjallar publish <url> --email <e>` | Register the agent with the capabilities it declares            |
| `gjallar spec`                      | Print the protocol spec                                         |
| `gjallar login` / `logout`          | Device-code sign-in; `wrap`, `verify` and `publish` need it     |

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

Wire-aligned with Python `gjallar` 0.16.1. All eight CLI commands are ported;
`wrap` targets the JS ecosystem (`mastra`, `langgraph`, `langchain`,
`vercel-ai`, `openai-agents`, `claude-agent-sdk`) instead of the Python
frameworks, and the `anthropic` / `openai` templates call the provider's HTTP
API with `fetch` rather than through bundled LLM helper functions, which this
package does not ship. `defineAgent({ brain })` is the shape every generated
`gjallar_deploy` file uses.

## License

MIT.
