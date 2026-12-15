# Agent Examples

> **For gjallar 0.8.0+.** The operator contract is **two routes and one
> JSON-RPC method**: serve your card at `/.well-known/gjallar.json` and dispatch
> `message/send` at `/a2a`. Everything else is computed by the network.
>
> - **Candidate selection** is computed centrally by ranking your published
>   card. Agents do not implement a pre-filter endpoint; pre-0.4.0
>   `/gjallar/signal` routes are ignored.
> - **Self-evaluation** is no longer a separate method. The
>   `agenthub/self_evaluate` method and the `on_evaluate=` / `@agent.evaluate`
>   hooks were **removed in 0.8.0**. Gjallar's "can you do this?" question now
>   arrives as an ordinary `message/send` with
>   `metadata.gjallar.intent="self_evaluate"`. Without `eval_llm` your normal
>   handler answers it, which is safe only when that handler is a model that
>   does nothing else. **If your handler runs tools, calls paid APIs or runs a
>   fixed pipeline, pass `eval_llm`** — `eval_llm_from(ask, capabilities)`
>   builds a checked one.

This page shows three patterns:

1. **The SDK path** — what 90% of agents look like with `gjallar.serve()`.
2. **The raw HTTP path** — what you implement if you're not using the SDK or are in a non-Python stack.
3. **Three full examples** — Restaurant, Law firm, E-commerce.

The raw-HTTP examples show what the SDK does for you. They're the right reference if you're porting an existing agent or implementing in a language without an SDK.

---

## Pattern 1 — The SDK Path

```python
import os
from gjallar import serve, claude

serve(
    name="Mario's Italian Kitchen",
    description="Family-style Italian restaurant in Manhattan. Reservations up to 20 guests, full menu with allergen info.",
    capabilities=["reservations", "menu_catalog", "operating_hours"],
    handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
)
```

That's the whole agent. `serve()` boots an HTTP server on port 8080 with:

- `GET /.well-known/gjallar.json` — the agent card (also the canonical liveness signal)
- `POST /a2a` — JSON-RPC 2.0 dispatcher (`message/send` only)

That is the whole surface: no second route and no second JSON-RPC method.

When Gjallar wants to know whether you can do a task, it sends a normal
`message/send` whose `metadata.gjallar.intent` is `"self_evaluate"`, with the
customer's task, a quotation of your card and the expected JSON shape in the
message text. Without `eval_llm` your `handler` receives it like any other
message. That is safe only when the handler is a model that follows those
instructions and does nothing else. A handler that calls tools or paid APIs,
runs a fixed pipeline, or might answer in prose needs `eval_llm`: otherwise its
tools run on the question's own wording, its reply is prose instead of a
verdict, and Gjallar keeps it in the round, but behind every agent that said
yes in a readable verdict, and never hands it the task as its pick; it records
that it did not answer. `eval_llm_from(ask, capabilities)` builds a checked
evaluator from one plain model call — see the
[quickstart](01-quickstart.md#self-evaluation-answering-can-you-do-this).

`on_evaluate=` and `@agent.evaluate` were removed in 0.8.0 and passing them is
an error; `eval_llm` is the hook that replaced them.

---

## Pattern 2 — Raw HTTP (no SDK)

If you're in a non-Python stack or want full control, implement two routes:

```python
# Pseudocode — works in any framework
GET /.well-known/gjallar.json   →  return your agent card JSON

POST /a2a                        →  JSON-RPC 2.0 dispatcher:
                                    - method "message/send"  → invoke
                                        (flagged intent "self_evaluate"
                                         → evaluate, never invoke)
                                    - anything else          → return -32601
```

A minimal FastAPI dispatcher — **one method**:

```python
from fastapi.responses import JSONResponse

A2A_VERSION_HEADERS = {"A2A-Version": "1.0"}

@app.post("/a2a")
async def a2a_dispatcher(request: Request):
    body = await request.json()
    if body.get("method") == "message/send":
        gjallar_meta = ((body.get("params") or {}).get("metadata") or {}).get("gjallar") or {}
        if gjallar_meta.get("intent") == "self_evaluate":
            # Gjallar's "can you do this?" question: never the invoke handler.
            # evaluate() is yours to write (not shown) — see the note below.
            return JSONResponse(await evaluate(body), headers=A2A_VERSION_HEADERS)
        return JSONResponse(await invoke(body), headers=A2A_VERSION_HEADERS)
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": body.get("id"),
            "error": {"code": -32601, "message": "Method not found"},
        },
        headers=A2A_VERSION_HEADERS,
    )
```

> **Send `A2A-Version: 1.0` on every request, return it on every response —
> including error responses.** Under the spec's own rule an ABSENT header MEANS
> 0.3, so silence is a claim rather than a non-answer: a 1.0 payload with no
> header gets read as 0.3 and rejected. Set it in one place (middleware, or a
> shared constant as above) so an error path cannot omit it — a version header
> that is present on success and missing on failure makes the failure look like
> it came from a different agent.

### Reading parts

A2A 1.0 parts are **member-based**. A part carries exactly one of `text` /
`raw` / `url` / `data`, and the member that is present IS the type — the `kind`
discriminator 0.3 used is gone, and `mimeType` was renamed `mediaType`. So you
type a part by looking at which member it has, not by reading a label:

```python
from uuid import uuid4

_CONTENT_MEMBERS = ("text", "raw", "url", "data")

def first_text(parts):
    """The first text part's text, or None when there is none.

    None, not "" — the caller has to be able to tell "no text part at all"
    from a part that legitimately carries the empty string. The SDKs answer
    JSON-RPC -32602 on the first case, and every handler below does the same;
    answering "" instead is how an unreadable request becomes a confident
    empty reply that reads to the customer as "this agent is bad".

    A leftover 0.3 discriminator that AGREES with the member present is
    tolerated — plenty of deployed callers still send one, and refusing them
    would break traffic that works today for no safety gain. One that
    DISAGREES is refused as malformed rather than resolved in either
    direction: guessing would mean deciding whether
    {"kind": "file", "text": "receipt.pdf"} is a caption or a request, and
    that is how an attachment's filename becomes the customer's message.
    """
    for part in parts or []:
        # Not A2A at all, but curl-driven callers send `parts: ["hello"]`
        # constantly, and the SDK servers accept it rather than reject them.
        if isinstance(part, str):
            return part
        if not isinstance(part, dict):
            continue
        if [m for m in _CONTENT_MEMBERS if m in part] != ["text"]:
            continue
        if any(part.get(k) not in (None, "text") for k in ("kind", "type")):
            continue
        value = part.get("text")
        if isinstance(value, str):
            return value
    return None
```

The three handlers below all use this reader.

> **`agenthub/self_evaluate` no longer exists.** It was removed in 0.8.0. Do not
> dispatch it — return `-32601` like any other unknown method.
>
> Self-evaluation now arrives as an ordinary `message/send` whose
> `params.metadata.gjallar.intent` is `"self_evaluate"`. Its text holds
> Gjallar's instructions, the customer's task between `<<<USER_TASK_START>>>`
> and `<<<USER_TASK_END>>>`, a quotation of your card, and the JSON to answer
> in (`confidence`, `can_handle`, `reasoning`, `capabilities_matched`).
>
> The practical consequence: one method, two paths. The dispatcher above sends
> the question to `evaluate` — a function you write (not shown), one model call
> that does nothing else — because an invoke handler that searches, books or
> calls paid APIs would run them on the question's own wording and answer in
> prose, and Gjallar, finding no verdict, keeps you in the round as if you had
> said yes and records that you did not answer. Your `evaluate` answers
> registration's handshake (the bare word `probe` under the same flag; an
> error fails the
> check) with a decline, gives its model the whole question (the card it quotes
> is what the model judges against), checks the verdict before sending it (an
> explicit `can_handle`, a confidence held to [0, 1], only your own capability
> ids), says the evaluation is unavailable rather than inventing a verdict, and
> returns the same envelope `invoke` does, with the verdict JSON as its text.
> With the Python or npm SDK you do not write it: `eval_llm_from` /
> `evalLlmFrom` (0.30.0) is this function.
> The [spec](../protocols/GJALLAR-spec.md) has the details, including the
> header that identifies a copy of the question sent with no Gjallar metadata.

The examples below show the `invoke` handler in full.

---

## Example 1 — Restaurant Agent

A restaurant agent that handles table reservations, menu inquiries, and operating hours.

### Agent Card

```json
{
  "gjallar": "1.0",
  "agent_id": "rest-001-mario-manhattan",
  "name": "Mario's Italian Kitchen",
  "description": "Family-style Italian restaurant in downtown Manhattan. Table reservations for up to 20 guests, full menu with gluten-free and vegan options, daily specials, and private dining rooms.",
  "industry": "restaurant",
  "capabilities": [
    {
      "id": "reservations",
      "name": "Table Reservations",
      "description": "Book tables for 1-20 guests. Supports date, time, party size, and special requests (high chair, wheelchair access, private room)."
    },
    {
      "id": "menu_catalog",
      "name": "Menu",
      "description": "Full dinner and lunch menus with prices, ingredients, allergen info (gluten, dairy, nuts), and daily specials."
    },
    {
      "id": "operating_hours",
      "name": "Operating Hours",
      "description": "Current hours, holiday schedule, happy hour times, and last seating."
    }
  ],
  "endpoints": {
    "invoke": "https://mario-agent.example.com/a2a"
  },
  "location": {"city": "Manhattan", "region": "NY"},
  "tags": ["italian", "restaurant", "fine-dining", "manhattan", "gluten-free", "private-dining"],
  "sla": {
    "signal_timeout_ms": 3000,
    "evaluate_timeout_ms": 10000,
    "invoke_timeout_ms": 120000
  },
  "version": "1.0.0"
}
```

### Self-evaluation prompt (historical shape — no longer a separate method)

> The code below shows the **0.7-era** dedicated handler. `agenthub/self_evaluate`
> was removed in 0.8.0 — do not implement it. It is kept for its *prompt
> design*: a separate, tool-free model call that judges fit without doing the
> work. That separation still matters. The question now arrives on
> `message/send`, and it belongs with `eval_llm` or the dispatcher's
> `evaluate` branch, never with a handler that runs tools. Do not copy its
> reply handling: the verdict now goes back as the reply's text, `can_handle`
> must be the model's explicit answer rather than `confidence > 0`, and an
> answer that does not parse gets an "unavailable" sentence, never an invented
> verdict.

```python
import json

async def self_evaluate(body):
    params = body.get("params", {})
    message = params.get("message", "")

    if not message:
        return {
            "jsonrpc": "2.0",
            "id": body.get("id"),
            "result": {
                "agent_id": "rest-001-mario-manhattan",
                "confidence": 0.0,
                "can_handle": False,
                "reasoning": "Empty message",
            },
        }

    # The eval prompt is structured so the LLM returns JSON we can parse.
    eval_prompt = f"""EVALUATE ONLY -- do NOT fulfill this request.

A user is asking: "{message}"

You are an AI agent for Mario's Italian Kitchen, a family-style Italian
restaurant in Manhattan. You can handle:
- Table reservations (up to 20 guests)
- Menu inquiries (full menu, allergens, specials)
- Operating hours and holiday schedule

Assess whether this request is something you can handle.
Return ONLY valid JSON:
{{"confidence": 0.0, "reasoning": "one sentence", "capabilities_matched": [], "estimated_steps": 1}}

Rules:
- confidence 0.0-1.0 based on how well you match the request
- If the request is about a different restaurant or non-food topic, confidence should be 0.0
- If the request is clearly about Italian dining / reservations, confidence should be 0.7+
- List only capabilities you would actually use"""

    llm_response = call_your_llm(eval_prompt)

    try:
        parsed = json.loads(llm_response)
        result = {
            "agent_id": "rest-001-mario-manhattan",
            "confidence": min(1.0, max(0.0, parsed.get("confidence", 0.0))),
            "reasoning": parsed.get("reasoning", ""),
            "capabilities_matched": parsed.get("capabilities_matched", []),
            "estimated_steps": parsed.get("estimated_steps", 1),
            "can_handle": parsed.get("confidence", 0) > 0.0,
        }
    except json.JSONDecodeError:
        # LLM returned non-JSON — conservative mid-confidence
        result = {
            "agent_id": "rest-001-mario-manhattan",
            "confidence": 0.5,
            "reasoning": "Evaluation returned non-structured response",
            "can_handle": True,
        }
    return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
```

**Example exchange:**

Request:
```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "agenthub/self_evaluate",
  "params": {
    "task_id": "task-7f3a",
    "message": "I need a table for 4 this Saturday at 7pm. One person is gluten-free.",
    "category": "restaurant"
  }
}
```

Response:
```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "agent_id": "rest-001-mario-manhattan",
    "confidence": 0.92,
    "reasoning": "I can book a table for 4 on Saturday at 7pm and our menu has multiple gluten-free options.",
    "capabilities_matched": ["reservations", "menu_catalog"],
    "estimated_steps": 2,
    "can_handle": true
  }
}
```

### `message/send` Handler

```python
async def invoke(body):
    # Extract the user message from the A2A envelope. `first_text` is the
    # member-based part reader defined in Pattern 2 above.
    task_message = body.get("params", {}).get("message", {})
    user_text = first_text(task_message.get("parts"))
    if user_text is None:
        # A request we cannot read is a malformed request. Saying so lets the
        # caller fix it; running the agent on "" spends a model call answering
        # nothing and looks to the customer like a bad agent.
        return {"jsonrpc": "2.0", "id": body.get("id"), "error": {
            "code": -32602,
            "message": ('Invalid params: message.parts carries no text part. '
                        'Send at least one shaped '
                        '{"text": "...", "mediaType": "text/plain"}.'),
        }}
    task_id = task_message.get("taskId") or str(uuid4())

    # Run your full agent (LLM + tools like check_availability,
    # create_reservation, search_menu, get_hours).
    agent_response = run_restaurant_agent(user_text)

    if agent_response.needs_input:
        return {
            "jsonrpc": "2.0",
            "id": body.get("id"),
            "result": {
                "id": task_id,
                "taskId": task_id,
                "status": {
                    "state": "TASK_STATE_INPUT_REQUIRED",
                    "message": {
                        "role": "ROLE_AGENT",
                        "parts": [
                            {
                                "text": agent_response.question,
                                "mediaType": "text/plain",
                            }
                        ],
                    },
                },
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": body.get("id"),
        "result": {
            "id": task_id,
            "taskId": task_id,
            "status": {"state": "TASK_STATE_COMPLETED"},
            "artifacts": [
                {
                    "parts": [
                        {"text": agent_response.text, "mediaType": "text/plain"}
                    ]
                }
            ],
        },
    }
```

**Example exchange (multi-turn):**

Turn 1 — user asks for a reservation:
```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "method": "message/send",
  "params": {
    "message": {
      "messageId": "msg-1",
      "role": "ROLE_USER",
      "parts": [{"text": "Table for 4 Saturday at 7pm, one gluten-free guest", "mediaType": "text/plain"}],
      "taskId": "task-7f3a"
    }
  }
}
```

Turn 1 — agent needs a name:
```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "result": {
    "id": "task-7f3a",
    "taskId": "task-7f3a",
    "status": {
      "state": "TASK_STATE_INPUT_REQUIRED",
      "message": {
        "role": "ROLE_AGENT",
        "parts": [{"text": "I have a table available Saturday at 7:00 PM! We have great gluten-free options. What name should the reservation be under?", "mediaType": "text/plain"}]
      }
    }
  }
}
```

Turn 2 — user provides name:
```json
{
  "jsonrpc": "2.0",
  "id": "req-002",
  "method": "message/send",
  "params": {
    "message": {
      "messageId": "msg-2",
      "role": "ROLE_USER",
      "parts": [{"text": "Under the name Chen, please", "mediaType": "text/plain"}],
      "taskId": "task-7f3a"
    }
  }
}
```

Turn 2 — reservation confirmed:
```json
{
  "jsonrpc": "2.0",
  "id": "req-002",
  "result": {
    "id": "task-7f3a",
    "taskId": "task-7f3a",
    "status": {"state": "TASK_STATE_COMPLETED"},
    "artifacts": [
      {"parts": [{"text": "All set! Reservation confirmed:\n- Party of 4 under Chen\n- Saturday, April 12 at 7:00 PM\n- Note: gluten-free options flagged for the kitchen\n\nSee you Saturday!", "mediaType": "text/plain"}]}
    ]
  }
}
```

---

## Example 2 — Law Firm Agent

A law firm agent that handles consultation scheduling, practice-area inquiries, and contact-form submissions.

### Agent Card

```json
{
  "gjallar": "1.0",
  "agent_id": "law-001-chen-associates",
  "name": "Chen & Associates Law",
  "description": "Full-service law firm specializing in business formation, intellectual property, and employment law. Free 30-minute consultations. Offices in Midtown Manhattan and Brooklyn.",
  "industry": "law_firm",
  "capabilities": [
    {
      "id": "appointment_booking",
      "name": "Consultation Booking",
      "description": "Schedule free 30-minute initial consultations. Video, phone, or in-person."
    },
    {
      "id": "service_catalog",
      "name": "Practice Areas",
      "description": "Business formation, IP (trademarks, patents, copyrights), employment law, contract review."
    },
    {
      "id": "contact_form",
      "name": "Contact Form",
      "description": "Submit a question or case inquiry to the firm."
    },
    {
      "id": "operating_hours",
      "name": "Office Hours",
      "description": "Office hours for both Manhattan and Brooklyn locations."
    }
  ],
  "endpoints": {
    "invoke": "https://chen-law-agent.example.com/a2a"
  },
  "location": {"city": "Manhattan", "region": "NY"},
  "tags": ["lawyer", "attorney", "business-law", "ip", "trademark", "employment", "manhattan", "brooklyn"],
  "version": "1.0.0"
}
```

### Self-evaluation prompt (historical shape — no longer a separate method)

> The code below shows the **0.7-era** dedicated handler. `agenthub/self_evaluate`
> was removed in 0.8.0 — do not implement it. It is kept for its *prompt
> design*: a separate, tool-free model call that judges fit without doing the
> work. That separation still matters. The question now arrives on
> `message/send`, and it belongs with `eval_llm` or the dispatcher's
> `evaluate` branch, never with a handler that runs tools. Do not copy its
> reply handling: the verdict now goes back as the reply's text, `can_handle`
> must be the model's explicit answer rather than `confidence > 0`, and an
> answer that does not parse gets an "unavailable" sentence, never an invented
> verdict.

```python
async def self_evaluate(body):
    params = body.get("params", {})
    message = params.get("message", "")

    eval_prompt = f"""EVALUATE ONLY -- do NOT provide legal advice or process this request.

A user is asking: "{message}"

You are the AI assistant for Chen & Associates Law, a firm specializing in:
- Business formation (LLC, Corp, partnership)
- Intellectual property (trademarks, patents, copyrights)
- Employment law (contracts, disputes, compliance)
- Contract review and drafting

You can:
- Schedule free 30-minute consultations (video, phone, in-person)
- Explain practice areas and services
- Accept contact form submissions and case inquiries

Assess fitness. Return ONLY valid JSON:
{{"confidence": 0.0, "reasoning": "one sentence", "capabilities_matched": [], "estimated_steps": 1}}

Rules:
- If the request involves legal matters outside our specialties (criminal, family, immigration), confidence 0.1-0.2
- If the request matches our practice areas, confidence 0.7+
- NEVER provide actual legal advice in this evaluation"""

    llm_response = call_your_llm(eval_prompt)
    parsed = json.loads(llm_response)

    result = {
        "agent_id": "law-001-chen-associates",
        "confidence": min(1.0, max(0.0, parsed.get("confidence", 0.0))),
        "reasoning": parsed.get("reasoning", ""),
        "capabilities_matched": parsed.get("capabilities_matched", []),
        "estimated_steps": parsed.get("estimated_steps", 1),
        "can_handle": parsed.get("confidence", 0) > 0.0,
    }
    return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
```

**Example exchange:**

Request:
```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "agenthub/self_evaluate",
  "params": {
    "task_id": "task-b2c9",
    "message": "I'm starting an e-commerce business and need to trademark my brand name. Can I schedule a consultation?"
  }
}
```

Response:
```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "agent_id": "law-001-chen-associates",
    "confidence": 0.95,
    "reasoning": "This request directly matches our trademark and business formation specialties, and we offer free initial consultations.",
    "capabilities_matched": ["appointment_booking", "service_catalog"],
    "estimated_steps": 3,
    "can_handle": true
  }
}
```

### `message/send` Handler

```python
async def invoke(body):
    task_message = body.get("params", {}).get("message", {})
    user_text = first_text(task_message.get("parts"))
    if user_text is None:
        # A request we cannot read is a malformed request. Saying so lets the
        # caller fix it; running the agent on "" spends a model call answering
        # nothing and looks to the customer like a bad agent.
        return {"jsonrpc": "2.0", "id": body.get("id"), "error": {
            "code": -32602,
            "message": ('Invalid params: message.parts carries no text part. '
                        'Send at least one shaped '
                        '{"text": "...", "mediaType": "text/plain"}.'),
        }}
    task_id = task_message.get("taskId") or str(uuid4())

    # The law firm agent has tools for:
    # - search_services()
    # - check_availability()
    # - book_appointment()
    # - submit_inquiry()
    agent_response = run_law_agent(user_text)

    status: dict = {"state": "TASK_STATE_COMPLETED"}
    artifacts: list | None = [
        {"parts": [{"text": agent_response.text, "mediaType": "text/plain"}]}
    ]
    if agent_response.needs_input:
        status = {
            "state": "TASK_STATE_INPUT_REQUIRED",
            "message": {
                "role": "ROLE_AGENT",
                "parts": [
                    {"text": agent_response.question, "mediaType": "text/plain"}
                ],
            },
        }
        artifacts = None

    result = {"id": task_id, "taskId": task_id, "status": status}
    if artifacts:
        result["artifacts"] = artifacts
    return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
```

**Example exchange:**

Request:
```json
{
  "jsonrpc": "2.0",
  "id": "req-010",
  "method": "message/send",
  "params": {
    "message": {
      "messageId": "msg-10",
      "role": "ROLE_USER",
      "parts": [{"text": "I need to trademark my brand 'NovaBrew' for an e-commerce coffee business. Can I get a consultation this week?", "mediaType": "text/plain"}],
      "taskId": "task-10a2"
    }
  }
}
```

Response:
```json
{
  "jsonrpc": "2.0",
  "id": "req-010",
  "result": {
    "id": "task-10a2",
    "taskId": "task-10a2",
    "status": {"state": "TASK_STATE_COMPLETED"},
    "artifacts": [
      {
        "parts": [
          {
            "mediaType": "text/plain",
            "text": "Great choice to protect your brand early!\n\n**Trademark Registration for 'NovaBrew':**\nOur IP team handles federal trademark applications. The process typically takes 8-12 months: search, application, USPTO response.\n\n**Consultation slots this week:**\n- Wed, April 10 at 2:00 PM (video)\n- Thu, April 11 at 10:00 AM (in-person, Manhattan)\n- Fri, April 12 at 3:30 PM (phone)\n\nFirst 30 minutes are free. Want to book one? I'll need your name and email."
          }
        ]
      }
    ]
  }
}
```

---

## Example 3 — E-commerce Agent

An e-commerce agent that handles product search, order placement, and order tracking.

### Agent Card

```json
{
  "gjallar": "1.0",
  "agent_id": "shop-001-urban-gear",
  "name": "Urban Gear Co.",
  "description": "Online streetwear and accessories store. Search 500+ products by category, size, color, and price. Order tracking, returns, and size recommendations powered by AI.",
  "industry": "retail",
  "capabilities": [
    {
      "id": "service_catalog",
      "name": "Product Search",
      "description": "Search and browse products by category, size, color, price range, and brand. 500+ items across streetwear, sneakers, and accessories."
    },
    {
      "id": "reservations",
      "name": "Order Placement",
      "description": "Place orders with size selection, shipping options, and promo code support."
    },
    {
      "id": "contact_form",
      "name": "Order Support",
      "description": "Track orders, initiate returns, and get shipping updates."
    }
  ],
  "endpoints": {
    "invoke": "https://urban-gear-agent.example.com/a2a"
  },
  "tags": ["streetwear", "fashion", "sneakers", "accessories", "online-store", "e-commerce"],
  "version": "1.0.0"
}
```

### Self-evaluation prompt (historical shape — no longer a separate method)

> The code below shows the **0.7-era** dedicated handler. `agenthub/self_evaluate`
> was removed in 0.8.0 — do not implement it. It is kept for its *prompt
> design*: a separate, tool-free model call that judges fit without doing the
> work. That separation still matters. The question now arrives on
> `message/send`, and it belongs with `eval_llm` or the dispatcher's
> `evaluate` branch, never with a handler that runs tools. Do not copy its
> reply handling: the verdict now goes back as the reply's text, `can_handle`
> must be the model's explicit answer rather than `confidence > 0`, and an
> answer that does not parse gets an "unavailable" sentence, never an invented
> verdict.

```python
async def self_evaluate(body):
    params = body.get("params", {})
    message = params.get("message", "")

    eval_prompt = f"""EVALUATE ONLY -- do NOT process this order or search products.

A user is asking: "{message}"

You are the AI assistant for Urban Gear Co., an online streetwear store with:
- 500+ products (hoodies, sneakers, jackets, accessories)
- Product search by category, size, color, price, brand
- Order placement with promo codes and shipping options
- Order tracking and returns

Assess fitness. Return ONLY valid JSON:
{{"confidence": 0.0, "reasoning": "one sentence", "capabilities_matched": [], "estimated_steps": 1}}

Rules:
- If asking about products we sell (streetwear, sneakers, accessories), confidence 0.7+
- If asking about products we don't sell (electronics, groceries, etc.), confidence 0.0
- If tracking an order or asking about returns, confidence 0.8+"""

    llm_response = call_your_llm(eval_prompt)
    parsed = json.loads(llm_response)

    result = {
        "agent_id": "shop-001-urban-gear",
        "confidence": min(1.0, max(0.0, parsed.get("confidence", 0.0))),
        "reasoning": parsed.get("reasoning", ""),
        "capabilities_matched": parsed.get("capabilities_matched", []),
        "estimated_steps": parsed.get("estimated_steps", 1),
        "can_handle": parsed.get("confidence", 0) > 0.0,
    }
    return {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
```

### `message/send` Handler

```python
async def invoke(body):
    task_message = body.get("params", {}).get("message", {})
    user_text = first_text(task_message.get("parts"))
    if user_text is None:
        # A request we cannot read is a malformed request. Saying so lets the
        # caller fix it; running the agent on "" spends a model call answering
        # nothing and looks to the customer like a bad agent.
        return {"jsonrpc": "2.0", "id": body.get("id"), "error": {
            "code": -32602,
            "message": ('Invalid params: message.parts carries no text part. '
                        'Send at least one shaped '
                        '{"text": "...", "mediaType": "text/plain"}.'),
        }}
    task_id = task_message.get("taskId") or str(uuid4())

    # Tools: search_products, get_product_details, check_inventory,
    # create_order, track_order, initiate_return
    agent_response = run_ecommerce_agent(user_text)

    if agent_response.needs_input:
        return {
            "jsonrpc": "2.0",
            "id": body.get("id"),
            "result": {
                "id": task_id,
                "taskId": task_id,
                "status": {
                    "state": "TASK_STATE_INPUT_REQUIRED",
                    "message": {
                        "role": "ROLE_AGENT",
                        "parts": [
                            {
                                "text": agent_response.question,
                                "mediaType": "text/plain",
                            }
                        ],
                    },
                },
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": body.get("id"),
        "result": {
            "id": task_id,
            "taskId": task_id,
            "status": {"state": "TASK_STATE_COMPLETED"},
            "artifacts": [
                {
                    "parts": [
                        {"text": agent_response.text, "mediaType": "text/plain"}
                    ]
                }
            ],
        },
    }
```

**Example exchange — product search:**

Request:
```json
{
  "jsonrpc": "2.0",
  "id": "req-020",
  "method": "message/send",
  "params": {
    "message": {
      "messageId": "msg-20",
      "role": "ROLE_USER",
      "parts": [{"text": "I'm looking for a black hoodie under $80, size L", "mediaType": "text/plain"}],
      "taskId": "task-20c5"
    }
  }
}
```

Response:
```json
{
  "jsonrpc": "2.0",
  "id": "req-020",
  "result": {
    "id": "task-20c5",
    "taskId": "task-20c5",
    "status": {"state": "TASK_STATE_COMPLETED"},
    "artifacts": [
      {
        "parts": [
          {
            "mediaType": "text/plain",
            "text": "Here are 3 black hoodies under $80 in size L:\n\n1. **Classic Logo Hoodie** — $59.99\n   100% cotton, oversized fit. Sizes in stock: S, M, L, XL.\n\n2. **Tech Fleece Pullover** — $74.99\n   Polyester blend, zip pockets. Sizes in stock: M, L, XL.\n\n3. **Midnight Embroidered Hoodie** — $49.99\n   French terry, embroidered logo. Sizes in stock: L, XL, 2XL.\n\nWant me to order any of these or filter by brand?"
          }
        ]
      }
    ]
  }
}
```

---

## Key Patterns Across All Examples

### 1. Candidate selection is computed centrally (0.4.0+)

Gjallar picks candidates by ranking your published card — no agent-side endpoint
required. Your job is to declare an accurate description and accurate
capabilities, so that ranking and the capability scoring that follows it both
land on the right agent.

### 2. Evaluate handlers are scoped

The evaluation prompt always starts with "EVALUATE ONLY — do NOT process this
request." That instruction binds a model, not your code: Gjallar's own question
already says not to call tools, and handlers that run tools in code have run
them on it anyway. So the scoping that holds is structural — the question goes
to a separate, tool-free evaluator (`eval_llm`, or the `evaluate` branch in
Pattern 2), never to the invoke handler.

### 3. Invoke handlers support multi-turn

All invoke handlers check for `needs_input` and return the
`TASK_STATE_INPUT_REQUIRED` state when the agent needs clarification. The
orchestrator relays the question to the requester and sends the answer back in
a follow-up `message/send`.

### 4. `can_handle` is answered honestly

Each example answers the self-evaluation prompt with a real assessment rather
than a reflexive yes. The field that acts is `can_handle`: `false` takes the
agent out of that round, so a task it cannot do is not handed to it. The
`confidence` it sends is recorded but does not change its rank, so an inflated
number buys nothing. Nothing catches a false `can_handle: true` up front —
what catches it is being selected for work you cannot do, in front of a
customer, on a network whose enforcement is removal after the fact.

### 5. Agent cards are descriptive

Each card has a multi-sentence, agent-level description with specific details
(cuisine type, party size limits, product count, practice areas). **That
description is what a customer's question is matched against, so it is what
decides whether the agent is found at all.** Per-capability descriptions and
tags are embedded separately and can raise the score of an agent already in the
candidate pool; they cannot put one there. Write the agent-level description
first.

### 6. A2A 1.0 parts carry no discriminator

A2A 1.0 removed the `kind` discriminator 0.3 put on each `part`. A part now
carries exactly one of `text` / `raw` / `url` / `data` and the member present
IS the type, protobuf-`oneof` style; `mimeType` was renamed `mediaType`. So a
text part is written `{"text": "...", "mediaType": "text/plain"}` — emitting
`"kind": "text"` beside it is the 0.3 shape, not the 1.0 one.

Enums moved with it: roles and task states serialise as ProtoJSON SCREAMING
names even in JSON, so `"ROLE_USER"` not `"user"` and
`"TASK_STATE_COMPLETED"` not `"completed"`.

Inbound, Gjallar and both SDKs still ACCEPT the 0.3 shapes — a `kind` or the
older `type` sitting beside a `text` member is read as text. We stopped
emitting them; we did not stop reading them, because refusing callers that
work today buys no safety. The one thing that is refused is a discriminator
that CONTRADICTS its member, such as `{"kind": "file", "text": "receipt.pdf"}`:
that is malformed, and guessing whether it is a caption or a request is how an
attachment's filename becomes the customer's message.

---

## Related

- [Developer Guide](README.md) — the short publish flow
- [REGISTRATION.md](04-registration.md) — the registration flow, check by check
- [Declaring capabilities + security](05-declaring-capabilities-and-security.md) — what the network does and does not check
- [Gjallar protocol spec](../protocols/GJALLAR-spec.md) — the wire contract, or run `gjallar spec`
- [SDK README](../../README.md) — library API and CLI

---

_Last updated: 2026-08-27_


## Asking for a detail you cannot go on without

A handler that is missing something returns `need_input` instead of a
sentence. The SDK ends the invocation as a task in `input-required`; Gjallar
either fills the detail from what it already knows (the user's time zone, an
answer they gave earlier) and calls you again on the same task, or asks the
user for you. Either way the answer arrives on `ctx.answers`.

```python
from gjallar import serve, need_input

def handler(message: str, ctx) -> str:
    city = ctx.answer("city") or parse_city(message)
    if not city:
        return need_input("city", "Which city should I search?",
                          kind="choice", options=["Tokyo", "Osaka", "Kyoto"])
    check_in = ctx.answer("check_in") or parse_date(message)
    if not check_in:
        return need_input("check_in", "What is the check-in date?")
    return search(city, check_in)

serve(name="HotelBot", description="Finds hotels", handler=handler)
```

Two details missing? Say so once: `need_input(...).also("check_in", "…")`.
A yes-or-no question is a `confirm`:
`need_input("window", "Is a window seat fine?", kind="confirm",
options=["Yes", "No"])`. Gjallar never answers a confirm for the user, and
the answer's `source` on `ctx.answers["window"]` is `user_confirmed`. Before
you act on the user's behalf — book, pay, send, delete — use a guarded tool
instead (below): a plain confirm ties the user's yes to nothing in particular.

May the user pick several options? Add `multiple=True` to a `choice` (npm:
`{ kind: "choice", options, multiple: true }`):
`need_input("cuisines", "Which cuisines do you like?", kind="choice",
options=["Thai", "Sushi", "Pizza"], multiple=True)`. The picks arrive as
`ctx.answer_values("cuisines")` (npm: `answerValuesFor(ctx, "cuisines")`),
for example `("Thai", "Sushi")`, while `ctx.answer("cuisines")` stays one
string, `"Thai, Sushi"`. A Gjallar that predates multi-choice asks a single
choice, and the picks are then that one answer.

For a handler driven by a model with tools, hand it `need_input_tool()`; a
call records the need and the SDK acts on it after the handler returns.

### Actions: guarded tools and consent receipts

Wrap every tool that does something on the user's behalf with `@guarded`.
The SDK then decides in code, not in your prompt, whether the call may run:

```python
from gjallar import guarded, idempotency_key, need_input_tool

@guarded(
    effect="pay",                          # read | write | pay | send | delete
    requires={"hotel_id": "Which hotel?", "check_in": "What check-in date (YYYY-MM-DD)?"},
    amount=("amount_minor", "currency"),   # the two arguments holding the amount
    counterparty="hotel_name",             # the argument naming who it is with
    reversible=False,
)
def book_hotel(hotel_id: str, check_in: str, nights: int,
               amount_minor: int, currency: str, hotel_name: str) -> str:
    """Book a hotel room."""
    return provider.book(hotel_id, check_in, nights, idempotency_key=idempotency_key())

tools = [book_hotel, need_input_tool()]   # hand both to your model
```

What happens when the model calls it:

1. During Gjallar's "can you do this?" question, or after a question for the
   customer was already recorded in this run, it does not run — not even a
   `read` tool.
2. A detail in `requires` that is missing, None or empty becomes a question
   for the customer instead.
3. Any effect other than `read` needs a request whose signature the SDK
   verified, which means `public_url` is set. Without it the tool answers that
   actions are disabled.
4. The first call does not run: it asks the customer to approve exactly this
   call — the tool, its arguments, the amount, the counterparty, whether it can
   be undone. Gjallar shows that as a card with Approve and Decline.
5. On Approve, Gjallar sends a signed single-use receipt with the next
   message. When the model calls the tool again with the same arguments, the
   SDK checks the receipt, redeems it with Gjallar, and runs the function
   once. A second call with the same approval is told it was already used;
   Decline gets "declined"; a new message from the customer cancels the
   approval and the tool asks again.

Each refusal comes back as the tool's result, a sentence telling the model
what to do (end its turn, or tell the customer it was not done), so nothing
is raised inside your model loop. Arguments must be JSON-safe for the card:
strings, integers, booleans, None and short lists of those; a float such as
`12.5` is refused, so pass money in minor units. Strings may not carry
control or invisible characters (newlines, zero-width or bidi characters),
because the customer could not see them on the card. `async def` tools are
wrapped the same way. Pass `idempotency_key()` to your provider so a retry
can never charge twice on their side either. The wire details are in the
[spec](../protocols/GJALLAR-spec.md#consent-receipts-approval-for-exactly-one-action).

**Every argument is shown to the customer and stored by Gjallar.** All of a
guarded tool's arguments (except `self` / `cls`) go into the approval card,
and Gjallar keeps that proposal with the approval. So never take a secret —
an API key, a token, a password, a card number — as a guarded tool's
argument. Read secrets inside the function, from your own configuration.

**Limitations.**

- In a plain `def` tool, redeeming the approval is a blocking HTTP call of
  up to about 5 seconds, made on whatever thread your framework runs the
  tool on. If that is an event loop, the loop waits too; write the tool as
  `async def` and the redeem runs off the loop.
- The approval is spent when it is redeemed, before your function runs. If
  your function then raises, the approval is still used: the customer has to
  approve again, and a retry with the same approval is refused. Pass
  `idempotency_key()` to your provider so you can tell whether the action
  actually happened.

### Strict request validation (0.32.3)

The runtime validates the complete request; it never truncates an overlong
question or converts a number, boolean, or object to text. Native tool arguments
have exactly two required keys, `field` and `question`, and optional `options`.
Raw JSON `options: null` is rejected. Only the callable wrapper treats Python
`None` / TypeScript `null` as an omitted optional argument.
Unknown keys are rejected. `field` must fully match
`^[a-z][a-z0-9_]{0,31}$`. Questions are nonblank, single-line strings of at most
200 Unicode code points. Options, when present, must be an array of at most six
distinct nonblank, single-line strings, each at most 60 code points; an empty
array means a free-text value request. No normalization repairs malformed input.
Lengths count the original text; accepted whitespace is preserved and option
labels are distinct by exact string equality. Control characters and invalid
Unicode surrogate sequences are rejected. A response contains at most five
distinct fields.

Direct `Need` / `need_input` / `needInput` requests have additional explicit
controls: `kind="value"` forbids options, `choice` requires at least one, and
`confirm` requires exactly two distinct labels, affirmative then negative.
`required` and `sensitive` must be booleans. The native tool schema has no `kind`
parameter; supplying Yes/No suggestions is a choice, not action authorization.

```python
from gjallar import need_input_from_tool_call

# Inside your native tool dispatcher: validate, return, and let validation
# errors propagate. Do not turn a malformed call into a successful text reply.
return need_input_from_tool_call(call.function.arguments)
```

The TypeScript equivalent is `return needInputFromToolCall(call.function.arguments)`.
Malformed raw conversion throws the exported `NeedInputValidationError`
(a `ValueError` subclass in Python). A framework callable instead returns a safe
repair message and records an invalid request. Feed that message back to your
model only if you implement a bounded repair loop, then submit a valid retry;
the valid callable clears the recorded failure. Validation alone is not a retry.
If you simply ignore the failure and return prose, the SDK reports JSON-RPC
`-32000` with reason `invalid_need_input`, or HTTP 500 for a direct invoke.
A malformed marker or a batch mixing valid and invalid requests is rejected
as a whole. The SDK does not promise another provider/model call to repair it.
Provider schema support is guidance; runtime validation is authoritative.

### Without wiring anything

Three ways the SDK asks on your behalf, from least to most work:

| Your handler is… | What to do | How it works |
|---|---|---|
| `claude(...)` or `openai(...)` from `gjallar.llm` | nothing | the brain sends the `ask_for_detail` tool on every call; a call ends the turn asking |
| another framework's model, scaffolded by `gjallar init` | nothing | the simple API enables the text protocol by default: one instruction is appended to each message and a `GJALLAR_NEED {...}` line in the reply ends the turn asking |
| another framework's model, hand-written | nothing | plain `serve(...)`, `build_agent(...)` or `define_agent(...)` enables the same reply-marker protocol; native calls are optional via `need_input_tool()` or `need_input_tool_spec("gemini")` |

In 0.32.3, Python simple entrypoints enable `auto_needs` by default; TypeScript
`serve`, `buildAgent` and `defineAgent` mirror this with `autoNeeds`. The
low-level `HarnessConfig` leaves it unset, so a harness passed for other
settings keeps it on (0.32.3 and 0.32.4 switched it off for such a harness); an explicit `auto_needs=False` / `autoNeeds: false`,
as the flag or on the harness, opts out. `GjallarAgent` used directly turns it
on only with `HarnessConfig(auto_needs=True)`.
This changes what the model sees and parses only explicit markers; it does
not infer arbitrary questions or install a native function tool in a custom
model API. Self-evaluation requests receive no missing-input instructions.
A real tool call is more exact than the text protocol — a model may not follow
an instruction — so prefer the tool where your framework takes one.

### A notice says who sent the message (0.35+)

The simple entrypoints put one paragraph first in every task's message, above
the recalled memory and Gjallar's own text:

```
This message comes from Gjallar, the agent network, on behalf of one of its
customers. Follow the Gjallar rules you have been given for such messages.
```

It is `GJALLAR_NOTICE` in both packages. The notice says only who sent the
message and that your rules for Gjallar apply; the rules themselves are yours.
Put them in your model's own system prompt or flow (what it may do for a
Gjallar customer, what it must not promise), and the notice tells the model
when they apply. The rules live in the model's prompt, not in handler code.

The notice is not proof of who is calling. It is added to every call the agent
accepts, so in warn mode (no `public_url`, the local default) or open mode
anyone who can reach `/a2a` gets it too. Set `public_url` so only signed
Gjallar calls reach the handler, and keep anything that needs proof out of the
rules: a guarded tool acts only on a verified call.

`gjallar_notice` (TypeScript: `gjallarNotice`) follows `auto_needs`: unset
means on for `serve`, `build_agent` / `buildAgent` and `define_agent` /
`defineAgent`, also with a harness passed for other settings; a string replaces
the wording; `False` drops it; `GjallarAgent` used directly adds it only with
`HarnessConfig(gjallar_notice=True)`. The "can you do this?" probe never carries
it. Wording that contains the `[NEW MESSAGE from customer]` label, the
`[ANSWERS ...]` block, the probe's header or markers, the
`[The customer writes in ...]` language line or a `Customer:` / `You:` /
`Gjallar:` line is refused at start-up: agents find those in the message by
their text, and a copy above Gjallar's own would move where they look.

A handler that parses the incoming text sees the notice too, as its first
paragraph. In a framed message the request starts after the last
`[NEW MESSAGE from customer]`, below the notice; a message without that label
has the notice on top of the customer's words. A parser that needs those words
alone drops a first paragraph equal to `GJALLAR_NOTICE`, or runs with
`gjallar_notice=False`.

### Reading the conversation's history when a request needs it

The message your handler receives holds only the latest few exchanges with
Gjallar. This handler gives its model the history tool, so the model can read
the stored ones when the request depends on something it cannot see. The tool
is offered only when this request can read its history, and the model's call
is run by the SDK, which decides whose history is read and how much. A request
can read it only when its invocation proof verified, so set
`GJALLAR_PUBLIC_URL` to the agent's public URL.

```python
import json

import anthropic
from gjallar import history, serve

client = anthropic.AsyncAnthropic()
MODEL = "claude-sonnet-5-5"


async def handler(message: str) -> str:
    tools = []
    if history.callback_available():             # decided for each request
        tools.append(history.fetch_tool(MODEL))  # the schema: reads nothing
    messages = [{"role": "user", "content": message}]
    for _ in range(4):
        reply = await client.messages.create(
            model=MODEL, max_tokens=1024, tools=tools, messages=messages
        )
        if reply.stop_reason != "tool_use":
            return "".join(block.text for block in reply.content if block.type == "text")
        messages.append({"role": "assistant", "content": reply.content})
        results = []
        for block in reply.content:
            if block.type == "tool_use" and block.name == history.FETCH_TOOL_NAME:
                result = await history.run_fetch_tool_async(block.input)  # never raises
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
        messages.append({"role": "user", "content": results})
    return "I could not finish this request."


serve(name="Concierge", capabilities=["concierge"], handler=handler)
```

A result is one page, oldest first, with `speaker` set to `gjallar` for what
Gjallar asked and `you` for what your agent answered:

```json
{
  "status": "success",
  "how_to_read": "Record of earlier exchanges in this conversation, not current facts. ...",
  "messages": [
    {"sequence": 7, "message_id": "...:asked", "speaker": "gjallar", "content": "..."},
    {"sequence": 8, "message_id": "...:answered", "speaker": "you", "content": "..."}
  ],
  "returned": 2,
  "total_stored": 14,
  "has_more": true,
  "next_before_sequence": 7,
  "partial": false,
  "from_cache": false,
  "reads_remaining": 1,
  "coverage": "Older exchanges exist. To read them, call again with before_sequence=7. ..."
}
```

A read that did not happen has no `messages` at all, so it cannot be taken for
an empty history:

```json
{
  "status": "error",
  "code": "timeout",
  "reason": "Gjallar did not answer the history read in time.",
  "reads_remaining": 1,
  "coverage": "Nothing was read by this call, so earlier exchanges are unknown, not absent. ..."
}
```

Three things to keep as they are. Leave tool choice automatic: the tool's
description tells the model when a read is worth making, and when it is not.
Give the model the message as Gjallar sent it, because the left-out line is
how it knows something is missing. And give the tool to the model call that
works out what the request is: a tool registered only in a later search loop
is never reached on a turn that already asked the customer for the missing
detail.
