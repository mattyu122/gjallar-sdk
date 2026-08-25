# Agent as App: Packaging (metadata-first)

> Added in 0.15.0. The first slice of "agent as app": declare verified, priced
> actions and publish your agent as a discoverable listing on the network. The
> agent brain stays yours (or a wrapped framework). gjallar does not build a
> runtime — it makes whatever you built publishable and trustworthy.

## The model: capability → Action

An app is a set of declared intents with permissions and a price. So is an
agent-app. The verifiable capability from 0.14.0 grows into an `Action`:

```python
from gjallar import define_agent, Action, Price, Probe
from gjallar import claude   # the brain is any handler; or wrap a framework agent

book = Action(
    id="book_reservation",
    description="Book a table for N people at a time; reply with a confirmation code.",
    tags=("booking", "table", "reservation"),
    probe=Probe(example_input="Book a table for 2 tonight at 7pm",
                expect=Probe.contains("confirm")),   # verification (0.14.0)
    price=Price(per_call="$0.05"),                    # declared price (metadata)
    scopes=("calendar:write",),                       # declared permission
)

agent = define_agent(
    name="Bella Italia",
    public_url="https://bella.fly.dev",   # required for signature_mode='auto' → strict
    actions=[book, menu, hours],
    brain=claude(api_key=...),            # any handler; framework wrap-adapters are a later increment
)
agent.run()
```

- `Action` extends the rich `CapabilitySpec` (the probe) with `price` and
  `scopes`. The probe never touches the card; `description`, `tags`, `price`
  and `scopes` are advertised so the network can find, list and price the
  action.
- `define_agent(brain=...)` is the runtime-agnostic entry. `brain` is just a
  handler today (your function, `claude()`, `openai()`, or any callable).
- The wire `Capability` model is unchanged (`id`/`name`/`description`/`tags`).

## Publishing

```
$ gjallar verify --probes https://bella.fly.dev    # prove the actions work (0.14.0)
$ gjallar publish https://bella.fly.dev --email you@biz.com --business "Bella Italia"
```

`publish` is the "app review" step. It runs the probes first and **refuses to
register if any action's probe is FAILING** — the harness gates the listing, not
your word. On pass, it POSTs your card URL to the network's public
`/api/v1/registry/apply`, which fetches the card (now carrying your actions +
price) and verifies it server-side. A verified listing is one whose actions
provably worked.

## What price is and is not

`Price` is **declared metadata** the network lists. It is **not settlement** —
the SDK does not move money. Mapping price onto real payment rails (AP2 mandates,
x402 micropayments) is a later increment; settlement is an external rail, not
something gjallar reinvents.

## Scope of this increment

In: `Action` (price + scopes), `define_agent(brain=...)`, `gjallar publish`.

Deliberately later: typed action input/output (structured calls), payment
settlement, framework wrap-adapters (`wrap_langgraph`/`wrap_adk`/…), and
intent-based smart routing.

## Backend dependency (for maintainers)

Advertising `price`/`scopes` on the card is a coordinated change: `gjallar-api`'s
`GjallarCapability` must accept the two additive fields, and the SDK must be
published + re-pinned with `scripts/check_sdk_schema.py` green before this ships.
See the packaging plan and `gjallar-api/COORDINATION.md`.
