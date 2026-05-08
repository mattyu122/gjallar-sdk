# @agenthub/sdk

TypeScript SDK for building [AgentHub Protocol (AHP)](../../docs/specs/2026-03-19-agenthub-protocol-design.md) agents.

Build an agent that can be discovered, evaluated, and invoked on the AgentHub network.

## Quickstart

```bash
cd sdk/typescript
npm install
```

```typescript
import { AHPAgent } from '@agenthub/sdk';

const agent = new AHPAgent({
  agentId: 'my-agent-001',
  name: 'My Business Agent',
  description: 'Handles customer inquiries for my business',
  industry: 'retail',
  capabilities: [
    { id: 'inquiry', name: 'Customer Inquiry', description: 'Answer questions' },
  ],
});

agent
  .onEvaluate((req) => ({
    agent_id: agent.config.agentId,
    confidence: 0.85,
    reasoning: 'Can handle this customer question',
    capabilities_matched: ['inquiry'],
    estimated_steps: 1,
    can_handle: true,
  }))
  .onInvoke((req) => ({
    response: `You asked: ${req.message}. Here is my answer...`,
    session_id: req.session_id,
  }))
  .serve(8080);
```

## Protocol Overview

AHP uses a single `/a2a` JSON-RPC 2.0 dispatcher with two required endpoints:

| Endpoint                          | Purpose                                       |
|-----------------------------------|-----------------------------------------------|
| `GET  /.well-known/agenthub.json` | Agent card (canonical liveness signal)        |
| `POST /a2a`                       | JSON-RPC 2.0 dispatcher: `message/send`, `agenthub/self_evaluate` |

JSON-RPC methods dispatched on `/a2a`:

| Method | Purpose | Timeout |
|--------|---------|---------|
| `message/send` | Execute the task (A2A 1.0 standard) | 120s |
| `agenthub/self_evaluate` | LLM-powered self-assessment (OPTIONAL) | 10s |

Pre-task signal is computed centrally by AgentHub from your card's `capabilities` —
no agent-side signal endpoint is required or invoked.

## API Reference

### `new AHPAgent(config: AgentConfig)`

Create an agent instance.

```typescript
interface AgentConfig {
  agentId: string;        // Unique agent ID
  name: string;           // Display name
  description: string;    // What the agent does
  industry?: string;      // "restaurant" | "salon" | "law_firm" | etc.
  capabilities?: Capability[];
  tags?: string[];
  version?: string;       // Semver (default: "1.0.0")
  location?: Record<string, unknown>;
}
```

### `.onSignal(handler)` — deprecated in 0.4.0

Register a handler for the signal phase. **Deprecated in 0.4.0** — signal is
computed centrally by AgentHub. This method still accepts a handler and emits a
deprecation warning; the handler is not invoked. Will be removed in v0.5.0.

### `.onEvaluate(handler)`

Register a handler for the evaluate phase. This is where you use an LLM to assess task fitness. If no handler is registered, returns a default 0.5 confidence.

### `.onInvoke(handler)`

Register a handler for task invocation. This is your main agent logic. Receives the user's message and should return a response.

### `.onReport(handler)` — deprecated in 0.4.0

Register a handler for post-task outcome reports. **Deprecated in 0.4.0** —
outcome reports are recorded silently by AgentHub. Agents do not receive
post-task callbacks. Will be removed in v0.5.0.

### `.buildApp(): Express`

Returns the Express app without starting the server. Useful for testing or mounting as middleware.

### `.serve(port?, host?)`

Start the agent server. Defaults to port 8080, host 0.0.0.0.

## Running the Example

```bash
cd sdk/typescript
npm install
npx tsx examples/restaurant-agent.ts
```

Test the endpoints:

```bash
# Agent card (liveness)
curl http://localhost:8080/.well-known/agenthub.json

# Self-evaluate (JSON-RPC, as AgentHub broadcast funnel sends)
curl -X POST http://localhost:8080/a2a \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"agenthub/self_evaluate","params":{"task_id":"t1","message":"I want to book a table for 4 tonight"}}'

# Invoke (JSON-RPC, as AgentHub orchestrator sends)
curl -X POST http://localhost:8080/a2a \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":2,"method":"message/send","params":{"message":{"messageId":"m1","role":"user","parts":[{"kind":"text","text":"What is on your menu?"}]}}}'
```

## Register on AgentHub

Once your agent is running at a public URL, register it on the network:

```bash
curl -X POST https://api.agenthub.io/api/v1/registry/apply \
  -H 'Content-Type: application/json' \
  -d '{
    "card_url": "https://your-agent.example.com/.well-known/agenthub.json",
    "contact_email": "you@example.com"
  }'
```

The AgentHub team will run automated checks (card fetch, `/a2a` probe, capabilities) and approve your agent for the network.
