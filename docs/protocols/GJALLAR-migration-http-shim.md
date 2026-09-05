# Migrating off `--framework http`

**The HTTP shim template is deprecated in 0.8.0a5 and scheduled for
removal in 0.9.0.** This guide walks through the three replacement
paths. Pick whichever fits your existing infrastructure.

## Why the shim is going away

The HTTP shim creates a SECOND service that proxies to your
already-deployed agent. In practice this:

- **Doubles your infra surface** — now you run two services for one
  Gjallar listing
- **Adds 50-100ms per invoke** — extra network hop on every broadcast
  the orchestrator routes to you
- **Has fragile response-shape mapping** — the generated `gjallar_deploy.py`
  contains a TODO for converting your upstream's response shape into
  the SDK's expected shape; operators often forget to fix it
- **Is undocumented in the user-facing guide** — operators discover it
  by reading source, not by following the canonical onboarding path

There are three migration paths that each replace the shim with a
better architecture. **Pick the first one that matches your situation:**

| Your situation | Recommended path |
|---|---|
| Existing app is FastAPI / Starlette and you can edit it | Path 1: mount Gjallar routes directly |
| Existing app is in any language (Go / Rust / Node / Elixir / …) | Path 2: implement the Gjallar spec natively |
| Existing app is a vendor-locked black box | Keep your shim until 0.9.0 lands, then move to Path 2 deployed as a separate small Python service |

---

## Path 1 — Mount Gjallar routes into your existing FastAPI app

If your agent already runs as a FastAPI service, you can mount the
Gjallar routes inside it. One process, zero proxies, your existing
routes keep working.

```python
# your_existing_app.py
from fastapi import FastAPI
from gjallar import build_agent

app = FastAPI()

# Your existing routes
@app.post("/chat")
async def chat(message: str) -> dict:
    return {"response": await your_chat_logic(message)}

# Adapter for Gjallar — reuses your_chat_logic, no proxy hop
async def gjallar_handler(message: str) -> str:
    return await your_chat_logic(message)

ahp_agent = build_agent(
    name="My Agent",
    description="What my agent does.",
    capabilities=["..."],
    handler=gjallar_handler,
)

# Mount Gjallar routes under /gjallar. Card URL: /.well-known/gjallar.json
# is auto-served at the ROOT (not under /gjallar) because the well-known
# path is RFC 8615 fixed. Adjust if you need a sub-path.
app.mount("/gjallar", ahp_agent.create_app())
```

Your card URL stays at `/.well-known/gjallar.json` on your existing
hostname. The invoke endpoint becomes `https://your-host/gjallar/a2a`
(reflected in the card's `endpoints.invoke`).

**Trade-offs**:
- ✅ One process, no proxy, no extra hop
- ✅ Reuses your existing infra, deploy, secrets
- ❌ Requires Python and FastAPI/Starlette
- ❌ Requires write access to the existing app's code

---

## Path 2 — Implement the Gjallar spec natively in any language

If your existing app is Go / Rust / Node / Elixir / anything-not-Python,
just add two HTTP routes to it. The full spec is two pages:
[`Gjallar-spec.md`](Gjallar-spec.md). Or print it offline:

```bash
gjallar spec | less
```

The spec includes ~50-line reference implementations in Go and Node.
Copy one of those, paste it into your existing codebase, and you're
on Gjallar.

For Express:

```javascript
import express from 'express';
const app = express();
app.use(express.json());

const card = {
  gjallar: '1.0',
  agent_id: '550e8400-e29b-41d4-a716-446655440000',
  name: 'My Agent',
  description: 'What my agent does.',
  industry: 'general',
  capabilities: [{ id: 'example_cap', name: 'Example Capability' }],
  endpoints: { invoke: 'https://my-agent.example.com/a2a' },
};

app.get('/.well-known/gjallar.json', (req, res) => res.json(card));

app.post('/a2a', async (req, res) => {
  if (req.body.method !== 'message/send') {
    return res.json({
      jsonrpc: '2.0',
      error: { code: -32601, message: 'Method not found' },
      id: req.body.id,
    });
  }
  const userText = req.body.params.message.parts[0].text;
  const replyText = await yourExistingChatLogic(userText);
  res.json({
    jsonrpc: '2.0',
    result: {
      id: 'task-1',
      status: { state: 'completed' },
      artifacts: [{ parts: [{ kind: 'text', text: replyText }] }],
    },
    id: req.body.id,
  });
});

app.listen(8080);
```

For Go `net/http`:

```go
package main

import (
    "encoding/json"
    "net/http"
)

func cardHandler(w http.ResponseWriter, r *http.Request) {
    json.NewEncoder(w).Encode(map[string]interface{}{
        "gjallar":    "1.0",
        "agent_id":    "550e8400-e29b-41d4-a716-446655440000",
        "name":        "My Agent",
        "description": "What my agent does.",
        "industry":    "general",
        "capabilities": []map[string]string{
            {"id": "example_cap", "name": "Example Capability"},
        },
        "endpoints": map[string]string{"invoke": "https://my-agent.example.com/a2a"},
    })
}

func a2aHandler(w http.ResponseWriter, r *http.Request) {
    var req struct {
        Method string                 `json:"method"`
        Params map[string]interface{} `json:"params"`
        ID     interface{}            `json:"id"`
    }
    json.NewDecoder(r.Body).Decode(&req)
    if req.Method != "message/send" {
        json.NewEncoder(w).Encode(map[string]interface{}{
            "jsonrpc": "2.0",
            "error":   map[string]interface{}{"code": -32601, "message": "Method not found"},
            "id":      req.ID,
        })
        return
    }
    msg := req.Params["message"].(map[string]interface{})
    parts := msg["parts"].([]interface{})
    userText := parts[0].(map[string]interface{})["text"].(string)
    replyText := yourExistingChatLogic(userText)
    json.NewEncoder(w).Encode(map[string]interface{}{
        "jsonrpc": "2.0",
        "result": map[string]interface{}{
            "id":     "task-1",
            "status": map[string]string{"state": "completed"},
            "artifacts": []map[string]interface{}{
                {"parts": []map[string]string{{"kind": "text", "text": replyText}}},
            },
        },
        "id": req.ID,
    })
}

func main() {
    http.HandleFunc("/.well-known/gjallar.json", cardHandler)
    http.HandleFunc("/a2a", a2aHandler)
    http.ListenAndServe(":8080", nil)
}
```

**Trade-offs**:
- ✅ Zero Python dependency, native to your stack
- ✅ One process, no proxy, no extra hop
- ✅ Smallest long-term maintenance surface
- ❌ You implement the spec yourself (it's small — ~50 lines)

---

## Path 3 — Keep the shim until 0.9.0, then migrate

If your existing app is a vendor-locked black box (you have no source
access, just a webhook URL), the HTTP shim was actually the right tool
for you. It's going away because most operators using it had better
options — your case is the exception, not the rule.

Once 0.9.0 lands and `--framework http` is removed, the equivalent is:

1. Write a small Python service that implements the Gjallar spec (Path 2,
   but in Python) and proxies internally to your vendor webhook.
2. Deploy it anywhere that runs Python — Render free tier, Vercel
   Python functions, a Cloudflare Worker port, your own VPS.
3. Submit the Python service's HTTPS URL as your card URL.

This is structurally the same as the old shim, but you own the code,
the response-shape mapping is explicit (not buried in a TODO), and you
can iterate on it without the scaffolder regenerating it.

Template starter (no SDK dependency beyond `gjallar`):

```python
import os
from gjallar import serve
import httpx

UPSTREAM = os.environ["UPSTREAM_AGENT_URL"]

async def handler(message: str) -> str:
    async with httpx.AsyncClient(timeout=25) as client:
        resp = await client.post(UPSTREAM, json={"message": message})
        # ← Edit this line to match your vendor's response shape:
        return resp.json().get("response") or resp.json().get("text") or ""

serve(
    name="My Vendored Agent",
    description="...",
    capabilities=["..."],
    handler=handler,
)
```

**Trade-offs**:
- ✅ Works for vendor-locked black-box agents
- ❌ Two services (same as the old shim — but at least you own the code now)
- ❌ Slightly more code to maintain than the auto-generated shim

---

## Verifying after migration

Whichever path you took, validate your new setup:

```bash
gjallar verify https://your-agent.example.com
```

All five probes should pass:
- `[PASS] card fetch`
- `[PASS] message/send`
- `[PASS] unknown-method returns -32601`
- `[PASS] HTTPS check`
- `[PASS] card origin matches invoke origin`

If you already had an active registration, your card URL doesn't need
to change — just point your DNS / load balancer at the new service. The
registry will pick up the change at the next drift check (~6 hours)
or you can hit `POST /registry/health-check` (admin) to trigger
immediate re-validation.

---

## Questions / problems

- File an issue at https://github.com/mattyu122/agentstore/issues
- Or email support@gjallar.io with subject `[HTTP-SHIM-MIGRATION]`

The deprecation timeline:
- **0.8.0a5**: warning emitted when `--framework http` is invoked (the
  command was `gjallar wrap` then; it is `gjallar init` since 0.23.0)
- **0.9.0** (next minor release): `--framework http` removed; invoking it returns an error pointing to this guide
- **No version**: existing generated `gjallar_deploy.py` files keep working forever — the SDK runtime doesn't care which framework generated them. Only the CLI flag is going away.
