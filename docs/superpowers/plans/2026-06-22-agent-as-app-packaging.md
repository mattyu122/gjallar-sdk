# Agent-as-App Packaging (Increment 1, metadata-first) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn a verified agent into a publishable agent-app: declare `Action`s (capability + price + scopes), wrap any brain, and `gjallar publish` to land a verified network listing. Runtime-agnostic, metadata-first.

**Architecture:** Extend the SDK-local `CapabilitySpec` into an `Action` (adds `price` + `scopes`), emit those onto the card (the one coordinated Seam B change), add a thin `define_agent(brain=...)` entry, and a `gjallar publish` command that gates on verified probes then POSTs the card URL to the existing public `/api/v1/registry/apply` endpoint (which fetches + verifies the card server-side). The agent brain stays a plain handler; framework wrap-adapters are a separate later increment.

**Tech Stack:** Python 3.11+, pydantic 2.13, httpx, pytest. Builds on 0.14.0 (`capabilities.py`, `_probe_runner.py`, the harness).

---

## Spec & prerequisites

Implements `docs/superpowers/specs/2026-06-22-agent-as-app-packaging-design.md`.
Depends on the 0.14.0 contract fix being in place: **`Capability` is the wire
model (`{id,name,description,tags}`); `CapabilitySpec` is the rich primitive.**
`Action` extends `CapabilitySpec`, NOT `Capability`.

Run all tests: `.venv/bin/python -m pytest tests/ -q` (currently 446 green; must stay green).

## Hard gate — Seam B is cross-repo

This increment puts `price`/`scopes` on the card, so it is **not** SDK-local.
The SDK tasks below can be built and committed, but **the SDK must NOT be
published (0.15.0) and re-pinned in `gjallar-api` until the backend change
(Phase 4) lands and `scripts/check_sdk_schema.py` passes.** Publishing a card the
server cannot ingest breaks contract #2. See §"Phase 4" for the exact backend diff.

## File structure

```
EDIT  src/gjallar/capabilities.py        + Price, Action (extends CapabilitySpec); normalize emits price/scopes
EDIT  src/gjallar/agent.py               get_card carries price/scopes (already reads agent.capabilities dicts)
NEW   src/gjallar/_publish_cmd.py        gjallar publish: probe-gate -> POST /registry/apply
EDIT  src/gjallar/cli.py                 wire `publish` subcommand
EDIT  src/gjallar/simple.py              define_agent(name, public_url, actions, brain) thin alias
EDIT  src/gjallar/__init__.py            export Action, Price, define_agent
EDIT  examples/reference-agent/main.py   one Action with a price
EDIT  CHANGELOG.md / docs/guides/        0.15.0 entry + packaging guide
NEW   tests/test_actions.py              Action/Price + card emission
NEW   tests/test_publish.py             publish gate + payload
COORD gjallar-api: GjallarCapability + price/scopes (Phase 4 — other repo)
```

---

## Phase 1 — Action + Price primitive

### Task 1: `Price` and `Action`

**Files:**
- Modify: `src/gjallar/capabilities.py`
- Test: `tests/test_actions.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_actions.py
from __future__ import annotations

from gjallar.capabilities import Action, CapabilityState, Price, Probe


def test_price_defaults():
    p = Price(per_call="$0.05")
    assert p.per_call == "$0.05"
    assert p.currency == "USD"
    assert p.model == "per_call"


def test_action_is_capabilityspec_compatible():
    a = Action(
        id="book",
        behavior="book a table",
        probe=Probe(example_input="book for 2", expect=Probe.contains("confirm")),
        price=Price(per_call="$0.05"),
        scopes=("calendar:write",),
    )
    # carries the verification surface like CapabilitySpec
    assert a.probe.expect.check("confirmed")[0] is True
    assert a.state == CapabilityState.NOT_STARTED
    # and the new packaging surface
    assert a.price.per_call == "$0.05"
    assert a.scopes == ("calendar:write",)


def test_action_without_probe_is_unverifiable():
    assert Action(id="x").state == CapabilityState.UNVERIFIABLE
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_actions.py -q`
Expected: FAIL — `ImportError: cannot import name 'Action'`

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/capabilities.py
@dataclass(frozen=True)
class Price:
    """Declared price metadata. NOT settled here — settlement maps onto AP2/x402
    in a later increment. ``model='free'`` (default when no price) means unpriced."""

    per_call: str | None = None      # e.g. "$0.05"
    currency: str = "USD"
    model: str = "per_call"          # per_call | per_outcome | free


@dataclass(frozen=True)
class Action:
    """A capability grown into an app 'intent': the CapabilitySpec verification
    surface (behavior + probe) plus packaging metadata (price + scopes). The
    rich, builder-local primitive — never put these on the wire ``Capability``."""

    id: str
    behavior: str = ""
    probe: Probe | None = None
    price: Price | None = None
    scopes: tuple[str, ...] = ()

    @property
    def state(self) -> CapabilityState:
        return (
            CapabilityState.UNVERIFIABLE if self.probe is None else CapabilityState.NOT_STARTED
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_actions.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/capabilities.py tests/test_actions.py
git commit -m "feat: Action + Price packaging primitives"
```

---

### Task 2: `normalize_capabilities` accepts `Action`, emits price/scopes onto the card

**Files:**
- Modify: `src/gjallar/capabilities.py`
- Test: `tests/test_actions.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_actions.py
from gjallar.capabilities import normalize_capabilities


def test_action_emits_price_and_scopes_into_card_and_registry():
    card, registry = normalize_capabilities([
        Action(
            id="book", behavior="book a table",
            probe=Probe(example_input="book", expect=Probe.contains("ok")),
            price=Price(per_call="$0.05"), scopes=("calendar:write",),
        ),
        "menu",  # plain capability: no price/scopes
    ])
    book = next(c for c in card if c["id"] == "book")
    assert book["price"] == {"per_call": "$0.05", "currency": "USD", "model": "per_call"}
    assert book["scopes"] == ["calendar:write"]
    # behavior/probe NEVER on the card
    assert "behavior" not in book and "probe" not in book
    # plain capability stays clean (no price/scopes keys)
    menu = next(c for c in card if c["id"] == "menu")
    assert "price" not in menu and "scopes" not in menu
    # the registry carries the Action for probing
    assert "book" in registry and registry["book"].probe is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_actions.py::test_action_emits_price_and_scopes_into_card_and_registry -q`
Expected: FAIL — `Action` not handled by `normalize_capabilities`; no `price`/`scopes` on card.

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/capabilities.py — in normalize_capabilities, ADD an Action branch
# BEFORE the CapabilitySpec branch (Action is the richer type):
        if isinstance(c, Action):
            entry: dict = {"id": c.id, "name": _title(c.id)}
            if c.price is not None:
                entry["price"] = {
                    "per_call": c.price.per_call,
                    "currency": c.price.currency,
                    "model": c.price.model,
                }
            if c.scopes:
                entry["scopes"] = list(c.scopes)
            card.append(entry)
            if c.probe is not None or c.behavior:
                registry[c.id] = c            # Action is probe-compatible (.probe)
            continue
```

(`registry[c.id] = c` stores the `Action`; `_probe_runner.run_probes` reads
`spec.probe`, which `Action` has, so no probe-runner change is needed.)

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_actions.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/capabilities.py tests/test_actions.py
git commit -m "feat: emit Action price/scopes onto the card (registry keeps behavior/probe)"
```

---

### Task 3: Card carries price/scopes end-to-end; unpriced agents stay byte-identical

**Files:**
- Test: `tests/test_card.py` (extend)

`get_card()` reads `agent.capabilities` (the normalized dicts), so price/scopes
flow through with no `agent.py` change. This task locks the behavior + the
backward-compat guarantee.

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_card.py
from gjallar.capabilities import Action, Price


def test_card_carries_action_price_and_scopes():
    agent = build_agent(
        name="Bella", handler=lambda m: "ok",
        capabilities=[Action(id="book", behavior="b",
                             probe=Probe(example_input="x", expect=Probe.contains("ok")),
                             price=Price(per_call="$0.05"), scopes=("calendar:write",))],
    )
    cap = agent.get_card("https://x.com")["capabilities"][0]
    assert cap["price"]["per_call"] == "$0.05"
    assert cap["scopes"] == ["calendar:write"]


def test_unpriced_agent_card_unchanged():
    # An agent with no Action price must emit a card with no price/scopes keys
    # (backward compat: identical to a plain-capability card).
    import json
    plain = build_agent(name="B", capabilities=["menu"], handler=lambda m: "ok").get_card("https://x.com")
    spec_only = build_agent(
        name="B", handler=lambda m: "ok",
        capabilities=[Action(id="menu", behavior="b",
                             probe=Probe(example_input="x", expect=Probe.contains("ok")))],
    ).get_card("https://x.com")
    assert json.dumps(spec_only, sort_keys=True) == json.dumps(plain, sort_keys=True)
```

- [ ] **Step 2: Run test to verify it fails / passes**

Run: `.venv/bin/python -m pytest tests/test_card.py -q`
Expected: PASS once Task 2 lands (this is a lock-in test; if `test_unpriced_agent_card_unchanged` fails, the Action branch is emitting empty price/scopes keys — fix the `if c.price`/`if c.scopes` guards).

- [ ] **Step 3: Commit**

```bash
git add tests/test_card.py
git commit -m "test: card carries Action price/scopes; unpriced card stays identical"
```

---

## Phase 2 — `define_agent(brain=...)` entry

### Task 4: `define_agent` thin alias (runtime-agnostic naming)

**Files:**
- Modify: `src/gjallar/simple.py`, `src/gjallar/__init__.py`
- Test: `tests/test_simple.py`

`brain` is any handler (the existing `claude()`/`openai()`/`echo()`/custom
callable shapes). Framework wrap-adapters (`wrap_langgraph`, etc.) are the
separate supply-expansion increment and are NOT in scope here.

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_simple.py
def test_define_agent_wires_actions_public_url_and_brain():
    from gjallar import Action, Probe, define_agent

    agent = define_agent(
        name="Bella",
        public_url="https://bella.example.com",
        actions=[Action(id="menu", behavior="b",
                        probe=Probe(example_input="x", expect=Probe.contains("ok")))],
        brain=lambda m: "ok",
    )
    assert agent._harness_config.public_url == "https://bella.example.com"
    assert "menu" in agent._capability_specs
    assert agent.get_card("https://bella.example.com")["capabilities"][0]["id"] == "menu"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_simple.py::test_define_agent_wires_actions_public_url_and_brain -q`
Expected: FAIL — `cannot import name 'define_agent'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/simple.py — add after build_agent
def define_agent(
    *,
    name: str,
    actions: list | None = None,
    brain: Handler,
    public_url: str | None = None,
    description: str = "",
    **kwargs,
) -> GjallarAgent:
    """Runtime-agnostic authoring entry: declare `actions`, plug in any `brain`
    (a handler, or a wrapped framework agent), set your `public_url`. Thin alias
    over build_agent — `actions` are capabilities, `brain` is the handler, and
    `public_url` flows into the harness so signature_mode='auto' can go strict."""
    from gjallar.harness import HarnessConfig

    harness = kwargs.pop("harness", None) or HarnessConfig()
    if public_url is not None:
        from dataclasses import replace
        harness = replace(harness, public_url=public_url)
    return build_agent(
        name=name, description=description, capabilities=actions,
        handler=brain, harness=harness, **kwargs,
    )
```

```python
# src/gjallar/__init__.py — extend imports + __all__
from gjallar.capabilities import Action, Assertion, CapabilitySpec, Price, Probe, Rubric
from gjallar.simple import Handler, build_agent, define_agent, serve
# add to __all__: "define_agent", "Action", "Price"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_simple.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/simple.py src/gjallar/__init__.py tests/test_simple.py
git commit -m "feat: define_agent(brain=...) runtime-agnostic authoring entry"
```

---

## Phase 3 — `gjallar publish`

### Task 5: `gjallar publish <url>` — probe-gate then register

**Files:**
- Create: `src/gjallar/_publish_cmd.py`
- Modify: `src/gjallar/cli.py`
- Test: `tests/test_publish.py`

`/api/v1/registry/apply` is **public (no auth)** and takes
`{agent_card_url, contact_email, business_name}`; the server fetches the card
from the URL and verifies it. `publish` runs the SDK probes locally as a gate,
then POSTs.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_publish.py
from __future__ import annotations

import pytest

from gjallar._publish_cmd import publish


class _Resp:
    def __init__(self, code=200, body=None):
        self.status_code = code
        self._body = body or {"registration_id": "reg-1", "status": "pending"}
    def json(self):
        return self._body


def test_publish_gates_on_failing_probe(monkeypatch):
    # one action whose probe FAILS against the (stubbed) live agent
    from gjallar.capabilities import Action, Probe
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("nope")))}
    posted = []
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=lambda body: {"result": {"artifacts": [{"parts": [{"text": "sorry"}]}]}},
        http_post=lambda url, json: posted.append((url, json)) or _Resp(),
    )
    assert rc == 1            # refused: probe failed
    assert posted == []       # never POSTed to the network


def test_publish_registers_when_probes_pass(monkeypatch):
    from gjallar.capabilities import Action, Probe
    specs = {"book": Action(id="book", probe=Probe(example_input="x", expect=Probe.contains("ok")))}
    posted = []
    rc = publish(
        base="https://bella.example.com", contact_email="a@b.com", business_name="Bella",
        specs=specs,
        probe_post=lambda body: {"result": {"artifacts": [{"parts": [{"text": "ok!"}]}]}},
        http_post=lambda url, json: posted.append((url, json)) or _Resp(),
    )
    assert rc == 0
    url, body = posted[0]
    assert url.endswith("/api/v1/registry/apply")
    assert body == {"agent_card_url": "https://bella.example.com/.well-known/gjallar.json",
                    "contact_email": "a@b.com", "business_name": "Bella"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_publish.py -q`
Expected: FAIL — `No module named 'gjallar._publish_cmd'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/_publish_cmd.py
"""``gjallar publish`` — gate on verified probes, then register the agent-app.

Reuses the public POST /api/v1/registry/apply endpoint (no auth): the server
fetches the agent's card from the URL and verifies it. We run the SDK probes
FIRST so a published agent is one whose actions actually passed (harness-owned,
not self-asserted)."""
from __future__ import annotations

from collections.abc import Callable

from gjallar._probe_runner import run_probes


def _api_base() -> str:
    import os
    return os.environ.get("GJALLAR_API_BASE", "http://localhost:8000").rstrip("/")


def publish(
    *,
    base: str,
    contact_email: str,
    business_name: str,
    specs: dict,
    probe_post: Callable[[dict], dict],
    http_post: Callable[..., object],
) -> int:
    base = base.rstrip("/")
    report = run_probes(specs, post=probe_post)
    failing = [r for r in report.results if r.state.value == "failing"]
    if failing:
        print(f"\n  publish refused — {len(failing)} capability probe(s) FAILING:")
        for r in failing:
            print(f"    ✗ {r.id}: {r.why}")
        print("  fix the agent (or the probe), re-run `gjallar verify --probes`, then publish.")
        return 1

    payload = {
        "agent_card_url": f"{base}/.well-known/gjallar.json",
        "contact_email": contact_email,
        "business_name": business_name,
    }
    resp = http_post(f"{_api_base()}/api/v1/registry/apply", json=payload)
    if resp.status_code not in (200, 201):
        print(f"  publish failed: HTTP {resp.status_code}")
        return 1
    data = resp.json()
    print(f"\n  published — registration {data.get('registration_id')} ({data.get('status')}).")
    return 0


def cmd_publish(args) -> int:
    """CLI entry: resolve specs (like verify --probes), probe the live agent, register."""
    import httpx

    from gjallar._verify_cmd import _resolve_specs

    base = args.url.rstrip("/")
    specs = _resolve_specs(getattr(args, "probes_from", None) or "auto")
    if not specs:
        print("  no verifiable capabilities declared — nothing to publish as verified.")
        return 1

    def _probe_post(body: dict) -> dict:
        return httpx.post(f"{base}/a2a", json=body, timeout=30).json()

    return publish(
        base=base,
        contact_email=args.email,
        business_name=args.business or args.url,
        specs=specs,
        probe_post=_probe_post,
        http_post=lambda url, json: httpx.post(url, json=json, timeout=30),
    )
```

```python
# src/gjallar/cli.py — in main(), add the publish subparser (mirror verify's args)
    publish_p = sub.add_parser("publish", help="publish a verified agent-app to the network")
    publish_p.add_argument("url", help="base URL of the running agent")
    publish_p.add_argument("--email", required=True, help="contact email for the registration")
    publish_p.add_argument("--business", help="business name (default: the url)")
    publish_p.add_argument("--probes-from", metavar="MODULE:ATTR", default=None,
                           help="module:attr of the built agent (default: import main.py)")
    from gjallar._publish_cmd import cmd_publish
    publish_p.set_defaults(func=cmd_publish)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_publish.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/_publish_cmd.py src/gjallar/cli.py tests/test_publish.py
git commit -m "feat: gjallar publish (probe-gated registration via /registry/apply)"
```

---

## Phase 4 — Seam B coordination (gjallar-api) — THE GATE

This is **not SDK code** — it is the coordinated backend change. Do it in
`gjallar-api`, in lockstep, before publishing the SDK.

- [ ] **Backend change (gjallar-api `app/models/gjallar.py`):** add optional
  `price` + `scopes` to `GjallarCapability` (additive, so SDK ⊆ server holds):

  ```python
  class GjallarCapability(BaseModel):
      id: str
      name: str
      description: str = ""
      tags: list[str] = Field(default_factory=list)
      price: dict | None = None          # NEW — {per_call, currency, model}
      scopes: list[str] = Field(default_factory=list)  # NEW
  ```

- [ ] **Registry storage:** persist/surface `price`/`scopes` in the registration
  record + listing (extend the columns the registry router reads/writes).
- [ ] **Contract check:** `scripts/check_sdk_schema.py` — contract #1 stays green
  (server now has the fields); contract #2 (card ingestible) now accepts the
  richer card. Add a sample card with `price`/`scopes` to the check's fixture.
- [ ] **Publish-and-pin sequence (COORDINATION.md):** publish SDK 0.15.0 →
  bump the pin in `gjallar-api/pyproject.toml` → run the contract check → green.

**Until this phase is green, do NOT publish the SDK.** The SDK changes can be
committed locally; they are inert to the backend until published + re-pinned.

---

## Phase 5 — Surface + docs

### Task 6: Export, dogfood, document

**Files:**
- Modify: `examples/reference-agent/main.py`, `CHANGELOG.md`
- Create: `docs/guides/06-agent-as-app-packaging.md`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_reference_agent.py
def test_reference_agent_has_a_priced_action(monkeypatch):
    agent = _load_reference_agent(monkeypatch)
    card = agent.get_card("https://bella.example.com")
    priced = [c for c in card["capabilities"] if c.get("price")]
    assert priced, "reference agent should demonstrate at least one priced Action"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_reference_agent.py::test_reference_agent_has_a_priced_action -q`
Expected: FAIL — reference agent declares no priced Action.

- [ ] **Step 3: Update the reference agent**

```python
# examples/reference-agent/main.py — switch one capability to a priced Action
from gjallar import Action, Price, Probe, build_agent, claude
# ... in the capabilities list, replace the reservations CapabilitySpec with:
        Action(
            id="reservations",
            behavior="Book a table given party size + time; reply with a confirmation.",
            probe=Probe(example_input="Book a table for 2 tonight", expect=Probe.contains("confirm")),
            price=Price(per_call="$0.05"),
            scopes=("calendar:write",),
        ),
```

- [ ] **Step 4: Run test + write docs**

Run: `.venv/bin/python -m pytest tests/test_reference_agent.py -q`
Expected: PASS

Write `docs/guides/06-agent-as-app-packaging.md`: the `Action` model, `define_agent(brain=...)`, `gjallar publish`, the price-is-metadata-not-settlement note, and the "agent = app" framing. Add a CHANGELOG 0.15.0 entry noting the **Seam B coordination requirement** (do not publish until gjallar-api ships the GjallarCapability change).

- [ ] **Step 5: Commit**

```bash
git add examples/reference-agent/main.py docs/guides/06-agent-as-app-packaging.md CHANGELOG.md tests/test_reference_agent.py
git commit -m "docs: agent-as-app packaging guide; dogfood a priced Action"
```

---

## Final verification

- [ ] `.venv/bin/python -m pytest tests/ -q` — all green (446 + new).
- [ ] `.venv/bin/ruff check src/gjallar/capabilities.py src/gjallar/_publish_cmd.py src/gjallar/simple.py src/gjallar/__init__.py` — clean.
- [ ] `.venv/bin/python -c "import gjallar; assert set(gjallar.Capability.model_fields)=={'id','name','description','tags'}"` — wire model still clean (the Action work must not touch `Capability`).
- [ ] Smoke: run the reference agent, `gjallar verify --probes <url>` passes, `gjallar publish <url> --email a@b.com` POSTs to a stub `/registry/apply` (point `GJALLAR_API_BASE` at a local stub) and returns 0.
- [ ] **Seam B gate:** confirm Phase 4 is done in `gjallar-api` and `check_sdk_schema.py` is green BEFORE publishing 0.15.0.

---

## Self-review notes (completed)

- **Spec coverage:** §3.1 Action/Price → Task 1; card emission §3.3 → Tasks 2-3; §3.2 define_agent/brain → Task 4; §3.4 publish → Task 5; §4 Seam B → Phase 4; backward compat §5 → Task 3 (`test_unpriced_agent_card_unchanged`); reference agent §8/dogfood → Task 6.
- **Type consistency:** `Price(per_call, currency, model)`, `Action(id, behavior, probe, price, scopes)`, `normalize_capabilities` Action branch, `publish(base, contact_email, business_name, specs, probe_post, http_post)`, `define_agent(name, actions, brain, public_url)` used identically across tasks. `Action.scopes` is a tuple everywhere (frozen-dataclass-safe default `()`); the card emits it as a list.
- **No-placeholder check:** every step has real code or a real command.
- **Guard preserved:** the 0.14.0 contract-#1 guard test still holds — `Action` extends `CapabilitySpec`, never `Capability`, so `Capability.model_fields` is untouched (final-verification check asserts this).
- **Deferred (not in plan):** typed action I/O, payment settlement, framework wrap-adapters, smart routing — all later increments per the spec's non-goals.
```
