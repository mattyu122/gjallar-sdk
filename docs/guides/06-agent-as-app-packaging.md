# Agent as App: Packaging (metadata-first)

> Added in 0.15.0. Updated in 0.20.0. The first slice of "agent as app":
> declare scoped actions and publish your agent as a discoverable listing on
> the network. The agent brain stays yours (or a wrapped framework). gjallar
> does not build a runtime — it makes whatever you built publishable.

## The model: capability → Action

An app is a set of declared intents with permissions. So is an agent-app. A
capability grows into an `Action`:

```python
from gjallar import define_agent, Action
from gjallar import claude   # the brain is any handler; or wrap a framework agent

book = Action(
    id="book_reservation",
    description="Book a table for N people at a time; reply with a confirmation code.",
    tags=("booking", "table", "reservation"),
    scopes=("calendar:write",),   # declared permission
)

agent = define_agent(
    name="Bella Italia",
    public_url="https://bella.fly.dev",   # required for signature_mode='auto' → strict
    actions=[book, menu, hours],
    brain=claude(api_key=...),            # any handler
)
agent.run()
```

- `Action` is a `CapabilitySpec` plus `scopes`. `description`, `tags` and
  `scopes` are all advertised so the network can find and list the action.
- `define_agent(brain=...)` is the runtime-agnostic entry. `brain` is just a
  handler (your function, `claude()`, `openai()`, or any callable).
- The wire `Capability` model is unchanged (`id`/`name`/`description`/`tags`).

> **Removed since this guide was written.** `Action(price=Price(...))` never
> shipped as a working field and `Price` is not importable — pricing is a
> separate, later increment (see below). `Action(probe=Probe(...))` was removed
> in 0.20.0; see
> [`05-declaring-capabilities-and-security.md`](05-declaring-capabilities-and-security.md)
> for why an operator-authored probe with an operator-authored answer key was
> not evidence for anybody.

## Publishing

```
$ gjallar verify https://bella.fly.dev     # check the endpoint answers
$ gjallar publish https://bella.fly.dev --email you@biz.com --business "Bella Italia"
```

`publish` POSTs your card URL to the network's authenticated
`/api/v1/registry/apply`, which fetches the card and checks it is reachable and
well-formed. What it lists is what your card **declares** — your words, marked
as your claim. The network does not verify that your agent can do what the
actions say, and does not rate it. The person choosing an agent reads the
claims and decides; an agent that misbehaves is demoted off the network
afterwards.

## What price is and is not

Pricing is **not modeled yet**. `Price` was sketched as declared metadata the
network would list, and never shipped: `Action` has no `price` field and
`Price` is not importable. It is **not settlement** either — the SDK does not
move money. Mapping price onto real payment rails (AP2 mandates, x402
micropayments) is a later increment; settlement is an external rail, not
something gjallar reinvents.

## Scope of this increment

In: `Action` (scopes), `define_agent(brain=...)`, `gjallar publish`.

Deliberately later: typed action input/output (structured calls), payment
settlement, importable framework adapters (`adapt_langgraph`/`adapt_adk`/…), and
intent-based smart routing.

## Backend dependency (for maintainers)

Advertising `scopes` on the card is a coordinated change: `gjallar-api`'s
`GjallarCapability` must accept the additive field, and the SDK must be
published + re-pinned with `scripts/check_sdk_schema.py` green before this ships.
See the packaging plan and `gjallar-api/COORDINATION.md`.
