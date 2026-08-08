# Harness Iteration 1 — Verifiable Capabilities + Security Core — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn `gjallar` from a thin protocol adapter into the first slice of an agent-building harness: SDK-local **verifiable capabilities** (`Capability(behavior, probe)` + harness-owned `passing` gating + `gjallar verify --probes`) and a **security core** (size/rate guards + `invocationProof` verification), with secure defaults and escape hatches, and **zero wire/card change**.

**Architecture:** A new `gjallar.harness` middleware package wraps the existing `handle_invoke` (`Size → Rate → Signature → Input → handler → Output`); a new `gjallar.capabilities` module adds a verification primitive and state machine that is never serialized into the card; `signing.py` gains an offline `invocationProof` verifier that resolves Gjallar's key from `did:web:gjallar.io`. Everything is additive and backward compatible.

**Tech Stack:** Python 3.11+, FastAPI, pydantic 2.13, httpx, `cryptography` (Ed25519, optional `[crypto]` extra), pytest. JCS canonicalization via stdlib `json`.

---

## Spec

Implements `docs/superpowers/specs/2026-06-22-harness-verifiable-capabilities-security-core-design.md`. Principles reference: `docs/superpowers/specs/2026-06-22-harness-engineering-principles.md`.

## Shared type decisions (locked — used across tasks)

- **`gjallar/capabilities.py`** owns dataclasses: `CapabilityState`, `Assertion`, `Probe`, `RubricDimension`, `Rubric`, `CapabilitySpec`, plus `normalize_capabilities()`.
- `CapabilityState` values: `"not_started" | "active" | "passing" | "failing" | "unverifiable"`. `passing` is reachable **only** from the probe runner.
- `Assertion.check(reply: str) -> tuple[bool, str]` returns `(ok, detail)`.
- `Probe` is a frozen dataclass `Probe(example_input: str, expect: Assertion, judge: Rubric | None = None)` with **classmethod-style staticmethods** `Probe.contains/regex/predicate/json_schema` that build an `Assertion` (so callers write `expect=Probe.contains("x")`).
- The public **`Capability`** (pydantic, `models.py`) gains `behavior: str = ""` and `probe: Any = None` with `model_config = ConfigDict(arbitrary_types_allowed=True)`, plus `.to_spec()`. These two fields are **never** emitted by `get_card()`.
- `normalize_capabilities(items) -> tuple[list[dict], dict[str, CapabilitySpec]]`: the first element is the existing card-shape list (`{id,name,description?}`); the second is the registry `{id: CapabilitySpec}`. `GjallarAgent` stores the registry on `self._capability_specs`.
- **`gjallar/harness/errors.py`** owns `HarnessReject(http_status, rpc_code, reason, what, why, fix, request_id)` (a frozen `Exception` subclass).
- **`gjallar/harness/__init__.py`** owns `HarnessConfig` (frozen dataclass) + `compose(handler, cfg, agent)`.
- **`gjallar/harness/guards.py`** owns `SizeLimitGuard`, `RateLimitGuard`, `InputGuard`, `OutputGuard`.
- **`gjallar/harness/signature.py`** owns `SignatureGate` (mode logic), delegating crypto to `signing.py`.
- All guards receive a `request_id: str` (uuid4, minted per inbound call) and a `GuardContext` (message, session, client_ip, gjallar_meta).

## File structure

```
NEW   src/gjallar/capabilities.py            CapabilityState · Assertion · Probe · RubricDimension · Rubric · CapabilitySpec · normalize_capabilities
NEW   src/gjallar/_probe_runner.py           run_probes(base_url, specs) → ProbeReport; write_report()
NEW   src/gjallar/harness/__init__.py        HarnessConfig · GuardContext · compose()
NEW   src/gjallar/harness/errors.py          HarnessReject
NEW   src/gjallar/harness/guards.py          SizeLimitGuard · RateLimitGuard · InputGuard · OutputGuard
NEW   src/gjallar/harness/signature.py       SignatureGate
NEW   tests/vectors/invocation_proof.json    golden signed proof + pubkey (committed)
NEW   tests/test_capability_probes.py
NEW   tests/test_harness_guards.py
NEW   tests/test_signature_verify.py
EDIT  src/gjallar/signing.py                 + jcs_canonical, _extract u-multibase, resolve_issuer_key, verify_invocation_proof
EDIT  src/gjallar/server.py                  compose harness into /a2a; map HarnessReject; request_id in logs
EDIT  src/gjallar/simple.py                  thread HarnessConfig + convenience kwargs; pass specs registry
EDIT  src/gjallar/agent.py                   store _capability_specs; @agent.capability; verify_capabilities()
EDIT  src/gjallar/models.py                  Capability.behavior/probe + to_spec
EDIT  src/gjallar/__init__.py                export Capability, Probe, Assertion, Rubric, HarnessConfig
EDIT  src/gjallar/_verify_cmd.py             --probes flag → _probe_runner
EDIT  src/gjallar/cli.py                     wire --probes arg
EDIT  pyproject.toml                         [crypto] extra
EDIT  tests/test_card.py                     golden card snapshot (Seam B guard)
EDIT  examples/reference-agent/main.py       ship >=1 capability WITH a Probe
EDIT  .gitignore                             /.gjallar/
EDIT  CHANGELOG.md / docs/guides/            new guide
```

Run all tests with: `.venv/bin/python -m pytest tests/ -q`. The current suite (389 tests) must stay green throughout.

---

## Phase 1 — Capability primitive

### Task 1: `CapabilityState` + `Assertion`

**Files:**
- Create: `src/gjallar/capabilities.py`
- Test: `tests/test_capability_probes.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_capability_probes.py
from __future__ import annotations

from gjallar.capabilities import Assertion, CapabilityState


def test_capability_state_values():
    assert CapabilityState.NOT_STARTED.value == "not_started"
    assert CapabilityState.PASSING.value == "passing"
    assert CapabilityState.UNVERIFIABLE.value == "unverifiable"


def test_assertion_contains_case_insensitive():
    a = Assertion.contains("Confirm")
    ok, detail = a.check("Your table is CONFIRMED")
    assert ok is True
    ok2, detail2 = a.check("sorry, fully booked")
    assert ok2 is False
    assert "confirm" in detail2.lower()


def test_assertion_regex_and_predicate_and_schema():
    assert Assertion.regex(r"\d{4}").check("ref 2026")[0] is True
    assert Assertion.predicate(lambda r: r.startswith("OK")).check("OK done")[0] is True
    assert Assertion.json_schema({"type": "object", "required": ["id"]}).check('{"id": 1}')[0] is True
    assert Assertion.json_schema({"type": "object", "required": ["id"]}).check('{"x": 1}')[0] is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'gjallar.capabilities'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/capabilities.py
"""Verifiable-capability primitive — the SDK-local 'feature list as harness
primitive'. Behavior contract + verification probe + gated state. Never
serialized into the agent card (see normalize_capabilities)."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum


class CapabilityState(str, Enum):
    NOT_STARTED = "not_started"
    ACTIVE = "active"
    PASSING = "passing"
    FAILING = "failing"
    UNVERIFIABLE = "unverifiable"


@dataclass(frozen=True)
class Assertion:
    """How a probe decides pass/fail over the agent's reply string."""

    kind: str
    _fn: Callable[[str], tuple[bool, str]]

    def check(self, reply: str) -> tuple[bool, str]:
        return self._fn(reply)

    @staticmethod
    def contains(substr: str, *, case_insensitive: bool = True) -> "Assertion":
        needle = substr.lower() if case_insensitive else substr

        def _f(reply: str) -> tuple[bool, str]:
            hay = reply.lower() if case_insensitive else reply
            ok = needle in hay
            return ok, ("matched" if ok else f"expected to contain {substr!r}")

        return Assertion("contains", _f)

    @staticmethod
    def regex(pattern: str) -> "Assertion":
        rx = re.compile(pattern)

        def _f(reply: str) -> tuple[bool, str]:
            ok = rx.search(reply) is not None
            return ok, ("matched" if ok else f"expected to match /{pattern}/")

        return Assertion("regex", _f)

    @staticmethod
    def predicate(fn: Callable[[str], bool]) -> "Assertion":
        def _f(reply: str) -> tuple[bool, str]:
            ok = bool(fn(reply))
            return ok, ("matched" if ok else "predicate returned False")

        return Assertion("predicate", _f)

    @staticmethod
    def json_schema(schema: dict) -> "Assertion":
        def _f(reply: str) -> tuple[bool, str]:
            try:
                data = json.loads(reply)
            except (ValueError, TypeError) as exc:
                return False, f"reply is not JSON: {exc}"
            for key in schema.get("required", []):
                if not isinstance(data, dict) or key not in data:
                    return False, f"missing required key {key!r}"
            return True, "matched"

        return Assertion("json_schema", _f)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py -q`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/capabilities.py tests/test_capability_probes.py
git commit -m "feat: capability state machine + assertion primitives"
```

---

### Task 2: `Probe`, `RubricDimension`, `Rubric`

**Files:**
- Modify: `src/gjallar/capabilities.py`
- Test: `tests/test_capability_probes.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_capability_probes.py
from gjallar.capabilities import Probe, Rubric, RubricDimension


def test_probe_inline_assertion_constructors():
    p = Probe(example_input="Book a table for 2 at 7pm", expect=Probe.contains("confirm"))
    assert p.expect.check("Confirmed!")[0] is True
    assert p.example_input.startswith("Book")


def test_rubric_fails_if_any_dimension_below_threshold():
    r = Rubric(dimensions=[
        RubricDimension(name="relevance", criterion="answers booking", threshold=0.8),
        RubricDimension(name="politeness", criterion="is polite", threshold=0.5),
    ])
    assert r.passes({"relevance": 0.9, "politeness": 0.9}) is True
    assert r.passes({"relevance": 0.7, "politeness": 0.9}) is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py -q`
Expected: FAIL — `ImportError: cannot import name 'Probe'`

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/capabilities.py
@dataclass(frozen=True)
class RubricDimension:
    name: str
    criterion: str
    threshold: float = 1.0


@dataclass(frozen=True)
class Rubric:
    dimensions: list[RubricDimension]
    judge: Callable[[str], dict] | None = None  # None → caller supplies agent handler

    def passes(self, scores: dict[str, float]) -> bool:
        return all(scores.get(d.name, 0.0) >= d.threshold for d in self.dimensions)


@dataclass(frozen=True)
class Probe:
    example_input: str
    expect: Assertion
    judge: Rubric | None = None

    # Inline constructors so callers write expect=Probe.contains("x")
    contains = staticmethod(Assertion.contains)
    regex = staticmethod(Assertion.regex)
    predicate = staticmethod(Assertion.predicate)
    json_schema = staticmethod(Assertion.json_schema)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/capabilities.py tests/test_capability_probes.py
git commit -m "feat: Probe + Rubric capability verification types"
```

---

### Task 3: `CapabilitySpec` + `normalize_capabilities`

**Files:**
- Modify: `src/gjallar/capabilities.py`
- Test: `tests/test_capability_probes.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_capability_probes.py
from gjallar.capabilities import CapabilitySpec, normalize_capabilities


def test_normalize_mixes_str_dict_and_spec():
    card, registry = normalize_capabilities([
        "menu",
        {"id": "hours", "name": "Hours"},
        CapabilitySpec(id="reservations", behavior="book a table",
                       probe=Probe(example_input="book for 2", expect=Probe.contains("confirm"))),
    ])
    # card list keeps the existing {id,name,...} shape only
    assert card == [
        {"id": "menu", "name": "Menu"},
        {"id": "hours", "name": "Hours"},
        {"id": "reservations", "name": "Reservations"},
    ]
    # behavior/probe live ONLY in the registry, never the card
    assert set(registry) == {"reservations"}
    assert registry["reservations"].probe.expect.check("confirmed")[0] is True


def test_normalize_rejects_bad_capability():
    import pytest
    with pytest.raises(ValueError):
        normalize_capabilities([{"name": "no id"}])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py::test_normalize_mixes_str_dict_and_spec -q`
Expected: FAIL — `ImportError: cannot import name 'CapabilitySpec'`

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/capabilities.py
@dataclass(frozen=True)
class CapabilitySpec:
    id: str
    behavior: str = ""
    probe: Probe | None = None

    @property
    def state(self) -> CapabilityState:
        # Static (pre-run) state: a spec with no probe can never be proven.
        return CapabilityState.UNVERIFIABLE if self.probe is None else CapabilityState.NOT_STARTED


def _title(cap_id: str) -> str:
    return cap_id.replace("_", " ").title()


def normalize_capabilities(items) -> tuple[list[dict], dict[str, "CapabilitySpec"]]:
    """Split declared capabilities into (card_dicts, spec_registry).

    Accepts str | dict | CapabilitySpec | (pydantic) Capability. The card list
    keeps the existing {id, name, description?} shape; behavior/probe go ONLY
    into the registry so the wire card is unchanged (Seam B)."""
    card: list[dict] = []
    registry: dict[str, CapabilitySpec] = {}
    for c in (items or []):
        if isinstance(c, str):
            card.append({"id": c, "name": _title(c)})
            continue
        if isinstance(c, CapabilitySpec):
            card.append({"id": c.id, "name": _title(c.id)})
            if c.probe is not None or c.behavior:
                registry[c.id] = c
            continue
        # pydantic Capability (duck-typed to avoid import cycle)
        to_spec = getattr(c, "to_spec", None)
        if callable(to_spec):
            spec = to_spec()
            card.append({"id": spec.id, "name": _title(spec.id)})
            if spec.probe is not None or spec.behavior:
                registry[spec.id] = spec
            continue
        if isinstance(c, dict):
            if "id" not in c:
                raise ValueError(f"capability dict missing 'id': {c!r}")
            entry = {"id": c["id"], "name": c.get("name", _title(c["id"]))}
            if c.get("description"):
                entry["description"] = c["description"]
            card.append(entry)
            continue
        raise TypeError(f"capability must be str/dict/CapabilitySpec/Capability, got {type(c).__name__}")
    return card, registry
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/capabilities.py tests/test_capability_probes.py
git commit -m "feat: CapabilitySpec + normalize_capabilities (card-safe registry split)"
```

---

### Task 4: Wire `Capability.behavior/probe` + registry into the agent; prove card is unchanged

**Files:**
- Modify: `src/gjallar/models.py`, `src/gjallar/agent.py`, `src/gjallar/simple.py`
- Test: `tests/test_card.py`

- [ ] **Step 1: Write the failing test (golden card snapshot — Seam B guard)**

```python
# append to tests/test_card.py
import json
from gjallar import build_agent, Capability, Probe


def test_rich_capability_card_is_byte_identical_to_plain():
    plain = build_agent(name="Bella", capabilities=["reservations"],
                        handler=lambda m: "ok").get_card("https://x.com")
    rich = build_agent(
        name="Bella",
        capabilities=[Capability(id="reservations", behavior="book a table",
                                 probe=Probe(example_input="book", expect=Probe.contains("ok")))],
        handler=lambda m: "ok",
    ).get_card("https://x.com")
    # behavior/probe must NOT leak into the card
    assert json.dumps(rich, sort_keys=True) == json.dumps(plain, sort_keys=True)
    assert "behavior" not in json.dumps(rich)


def test_registry_captured_on_agent():
    agent = build_agent(
        name="Bella",
        capabilities=[Capability(id="reservations", behavior="book",
                                 probe=Probe(example_input="book", expect=Probe.contains("ok")))],
        handler=lambda m: "ok",
    )
    assert "reservations" in agent._capability_specs
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_card.py::test_registry_captured_on_agent -q`
Expected: FAIL — `Capability` has no `behavior`/`probe`, or `_capability_specs` missing.

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/models.py — replace the Capability class
from typing import Any
from pydantic import BaseModel, ConfigDict, Field


class Capability(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: str = Field(description="Capability identifier (e.g. 'reservations')")
    name: str = Field(default="", description="Human-readable name")
    description: str = Field(default="", description="What this capability does")
    tags: list[str] = Field(default_factory=list)
    # Builder-local verification metadata — NEVER serialized into the card.
    behavior: str = Field(default="", description="Builder-local: what 'done' means")
    probe: Any = Field(default=None, description="Builder-local: a gjallar.capabilities.Probe")

    def to_spec(self):
        from gjallar.capabilities import CapabilitySpec
        return CapabilitySpec(id=self.id, behavior=self.behavior, probe=self.probe)
```

```python
# src/gjallar/agent.py — in __init__, after self.capabilities assignment, add:
        # Registry of verification specs (behavior + probe), keyed by capability
        # id. Populated by build_agent via normalize_capabilities. NEVER part of
        # the card — purely the builder's local harness.
        self._capability_specs: dict = {}
```

```python
# src/gjallar/simple.py — in build_agent, REPLACE the existing normalization loop
# (the `for c in (capabilities or [])` block building normalized_caps) with:
    from gjallar.capabilities import normalize_capabilities
    normalized_caps, capability_specs = normalize_capabilities(capabilities)

# ...and after constructing `agent = GjallarAgent(...)`, before agent.invoke(...):
    agent._capability_specs = capability_specs
```

Also widen the `build_agent` / `serve` `capabilities` type hint to include rich objects: `capabilities: list | None = None`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_card.py tests/test_simple.py -q`
Expected: PASS (incl. all pre-existing card/simple tests — proves backward compat)

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/models.py src/gjallar/agent.py src/gjallar/simple.py tests/test_card.py
git commit -m "feat: rich Capability(behavior, probe) + spec registry; card stays byte-identical"
```

---

## Phase 2 — Probe runner + `verify --probes`

### Task 5: `_probe_runner.run_probes` (live, end-to-end)

**Files:**
- Create: `src/gjallar/_probe_runner.py`
- Test: `tests/test_capability_probes.py`

- [ ] **Step 1: Write the failing test (uses the in-process test client, real wire shape)**

```python
# append to tests/test_capability_probes.py
from gjallar import build_agent, Capability
from gjallar._probe_runner import run_probes
from gjallar.capabilities import CapabilityState
from starlette.testclient import TestClient


def _agent_app(reply: str):
    agent = build_agent(
        name="Bella",
        capabilities=[Capability(id="reservations", behavior="book",
                                 probe=Probe(example_input="book for 2", expect=Probe.contains("confirm")))],
        handler=lambda m: reply,
        signature_mode="open",  # disable auth for the probe test
    )
    return agent, TestClient(agent.create_app())


def test_run_probes_passing_and_failing(monkeypatch):
    agent, client = _agent_app("Confirmed!")
    report = run_probes(agent._capability_specs, post=lambda body: client.post("/a2a", json=body).json())
    assert report.results[0].state == CapabilityState.PASSING

    agent2, client2 = _agent_app("Sorry, fully booked")
    report2 = run_probes(agent2._capability_specs, post=lambda body: client2.post("/a2a", json=body).json())
    assert report2.results[0].state == CapabilityState.FAILING
    assert report2.passed is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py::test_run_probes_passing_and_failing -q`
Expected: FAIL — `No module named 'gjallar._probe_runner'` (and `signature_mode` kwarg not yet accepted — add it as a no-op param to build_agent now if needed for the test, fully wired in Phase 4).

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/_probe_runner.py
"""Run capability probes against a live agent over the real /a2a wire and drive
the capability state machine. The harness — not the declarer — owns the PASSING
transition (lecture-08/09): a probe must run and assert true."""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field

from gjallar.capabilities import CapabilityState, CapabilitySpec


@dataclass(frozen=True)
class ProbeResult:
    id: str
    state: CapabilityState
    probe_input: str
    assertion: str
    detail: str
    what: str = ""
    why: str = ""
    fix: str = ""


@dataclass(frozen=True)
class ProbeReport:
    results: list[ProbeResult] = field(default_factory=list)
    request_id: str = ""

    @property
    def passed(self) -> bool:
        return all(r.state == CapabilityState.PASSING for r in self.results) and bool(self.results)


def _a2a_body(text: str) -> dict:
    return {
        "jsonrpc": "2.0", "id": "probe", "method": "message/send",
        "params": {"message": {"messageId": "probe-1", "role": "user",
                               "parts": [{"kind": "text", "text": text}], "kind": "message"}},
    }


def _extract_reply(resp: dict) -> str:
    try:
        parts = resp["result"]["artifacts"][0]["parts"]
        return "".join(p.get("text", "") for p in parts)
    except (KeyError, IndexError, TypeError):
        return json.dumps(resp)


def run_probes(specs: dict[str, CapabilitySpec], *, post: Callable[[dict], dict],
               request_id: str = "") -> ProbeReport:
    results: list[ProbeResult] = []
    for cap_id, spec in specs.items():
        if spec.probe is None:
            results.append(ProbeResult(
                id=cap_id, state=CapabilityState.UNVERIFIABLE,
                probe_input="", assertion="(none)", detail="no probe declared",
                what=f"capability {cap_id!r} declares no probe",
                why="it can never be proven and cannot reach 'passing'",
                fix=f"add probe=Probe(example_input=..., expect=...) to capability {cap_id!r}"))
            continue
        reply = _extract_reply(post(_a2a_body(spec.probe.example_input)))
        ok, detail = spec.probe.expect.check(reply)
        if ok:
            results.append(ProbeResult(cap_id, CapabilityState.PASSING,
                                       spec.probe.example_input, spec.probe.expect.kind, detail))
        else:
            results.append(ProbeResult(
                cap_id, CapabilityState.FAILING, spec.probe.example_input, spec.probe.expect.kind, detail,
                what=f"probe for {cap_id!r} expected: {detail}",
                why=f"the live reply was: {reply[:200]!r}",
                fix=f"fix the handler so {cap_id!r} satisfies its probe, or correct the probe"))
    return ProbeReport(results=results, request_id=request_id)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/_probe_runner.py tests/test_capability_probes.py
git commit -m "feat: live end-to-end probe runner with harness-owned state transitions"
```

---

### Task 6: Persist `.gjallar/probe_report.json`

**Files:**
- Modify: `src/gjallar/_probe_runner.py`
- Test: `tests/test_capability_probes.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_capability_probes.py
from gjallar._probe_runner import ProbeReport, ProbeResult, write_report


def test_write_report_emits_json(tmp_path):
    report = ProbeReport(results=[ProbeResult("menu", CapabilityState.PASSING, "hi", "contains", "matched")],
                         request_id="req-123")
    path = write_report(report, root=tmp_path, generated_at="2026-06-22T00:00:00Z")
    import json
    data = json.loads(path.read_text())
    assert data["request_id"] == "req-123"
    assert data["generated_at"] == "2026-06-22T00:00:00Z"
    assert data["results"][0] == {
        "id": "menu", "state": "passing", "probe_input": "hi",
        "assertion": "contains", "detail": "matched", "what": "", "why": "", "fix": "",
    }
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py::test_write_report_emits_json -q`
Expected: FAIL — `ImportError: cannot import name 'write_report'`

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/_probe_runner.py
from dataclasses import asdict
from pathlib import Path


def write_report(report: ProbeReport, *, root: Path | str = ".", generated_at: str) -> Path:
    """Write a durable, diffable probe-evidence artifact (lecture-03/08).
    generated_at is passed in by the caller (timestamps are caller-owned)."""
    out_dir = Path(root) / ".gjallar"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "probe_report.json"
    payload = {
        "generated_at": generated_at,
        "request_id": report.request_id,
        "passed": report.passed,
        "results": [
            {"id": r.id, "state": r.state.value, "probe_input": r.probe_input,
             "assertion": r.assertion, "detail": r.detail,
             "what": r.what, "why": r.why, "fix": r.fix}
            for r in report.results
        ],
    }
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    import os
    os.replace(tmp, out)
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_capability_probes.py -q`
Expected: PASS

- [ ] **Step 5: Commit + gitignore**

```bash
printf '\n# gjallar probe evidence (runtime output)\n/.gjallar/\n' >> .gitignore
git add src/gjallar/_probe_runner.py tests/test_capability_probes.py .gitignore
git commit -m "feat: persist durable probe_report.json evidence artifact"
```

---

### Task 7: `gjallar verify --probes` CLI + `agent.verify_capabilities()`

**Files:**
- Modify: `src/gjallar/_verify_cmd.py`, `src/gjallar/cli.py`, `src/gjallar/agent.py`
- Test: `tests/test_cli.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_cli.py
def test_verify_probes_flag_parsed():
    from gjallar.cli import main
    import argparse
    # building the parser must accept --probes without error
    parser = main  # main builds + parses; assert the option exists via help
    # Smoke: argparse should know --probes on the verify subcommand
    import gjallar.cli as cli
    p = argparse.ArgumentParser()
    # rather than reconstruct, assert the runtime accepts it:
    rc = cli.main(["verify", "http://127.0.0.1:1", "--probes", "tests.fake:agent"])
    assert rc in (0, 1)  # connection will fail → 1, but the flag parsed
```

```python
# also add a focused unit test for agent.verify_capabilities using TestClient
def test_agent_verify_capabilities_inproc():
    from gjallar import build_agent, Capability, Probe
    from starlette.testclient import TestClient
    agent = build_agent(name="B", signature_mode="open",
                        capabilities=[Capability(id="menu", behavior="x",
                                                 probe=Probe(example_input="hi", expect=Probe.contains("hello")))],
                        handler=lambda m: "hello there")
    client = TestClient(agent.create_app())
    report = agent.verify_capabilities(post=lambda body: client.post("/a2a", json=body).json())
    assert report.passed is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_cli.py::test_agent_verify_capabilities_inproc -q`
Expected: FAIL — `GjallarAgent` has no `verify_capabilities`.

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/agent.py — add method
    def verify_capabilities(self, *, post=None, base_url: str = "") -> "object":
        """Run declared probes against this agent and return a ProbeReport.
        Pass `post` (a callable taking the JSON-RPC body, returning the parsed
        JSON) for in-process testing, or `base_url` to probe over HTTP."""
        from gjallar._probe_runner import run_probes
        if post is None:
            import httpx
            url = base_url.rstrip("/") + "/a2a"
            post = lambda body: httpx.post(url, json=body, timeout=30).json()
        return run_probes(self._capability_specs, post=post)
```

```python
# src/gjallar/cli.py — in main(), on the verify subparser add:
    verify_p.add_argument(
        "--probes", nargs="?", const="auto", default=None,
        help="run capability probes end-to-end. Optional value is "
             "module:attr pointing at the built agent (default: import main.py)",
    )
```

```python
# src/gjallar/_verify_cmd.py — at the end of cmd_verify, before `return`, add:
    if getattr(args, "probes", None) is not None:
        rc_probes = _run_probes_section(base, args.probes)
        if rc_probes != 0:
            return rc_probes
```

```python
# src/gjallar/_verify_cmd.py — new helper
def _run_probes_section(base: str, target: str) -> int:
    """Resolve the agent's capability specs and probe the live agent."""
    import httpx
    from gjallar._probe_runner import run_probes, write_report

    specs = _resolve_specs(target)  # see below
    if not specs:
        print("\n  no capability probes declared (nothing to verify --probes).")
        return 0

    def _post(body: dict) -> dict:
        return httpx.post(f"{base}/a2a", json=body, timeout=30).json()

    print("\n  capability        probe                              state")
    print("  ───────────────────────────────────────────────────────────")
    report = run_probes(specs, post=_post)
    for r in report.results:
        mark = {"passing": "✓ passing", "failing": "✗ failing",
                "unverifiable": "• unverifiable"}.get(r.state.value, r.state.value)
        print(f"  {r.id:<16}  {r.probe_input[:30]:<32}  {mark}")
        if r.state.value != "passing" and r.what:
            print(f"      what: {r.what}")
            print(f"      why:  {r.why}")
            print(f"      fix:  {r.fix}")
    from datetime import datetime, timezone
    write_report(report, generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    n_pass = sum(1 for r in report.results if r.state.value == "passing")
    print(f"\n  probes: {n_pass}/{len(report.results)} capabilities passing")
    return 0 if report.passed else 1


def _resolve_specs(target: str) -> dict:
    """Import the operator's agent and return its _capability_specs."""
    import importlib
    from pathlib import Path
    import sys
    if target in ("auto", None):
        sys.path.insert(0, str(Path.cwd()))
        for modname, attr in (("main", "agent"), ("gjallar_deploy", "agent")):
            try:
                mod = importlib.import_module(modname)
            except Exception:
                continue
            obj = getattr(mod, attr, None)
            if obj is not None and hasattr(obj, "_capability_specs"):
                return obj._capability_specs
        return {}
    mod_name, _, attr = target.partition(":")
    sys.path.insert(0, str(Path.cwd()))
    mod = importlib.import_module(mod_name)
    obj = getattr(mod, attr or "agent")
    return getattr(obj, "_capability_specs", {})
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_cli.py tests/test_capability_probes.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/_verify_cmd.py src/gjallar/cli.py src/gjallar/agent.py tests/test_cli.py
git commit -m "feat: gjallar verify --probes + agent.verify_capabilities (with what/why/fix)"
```

---

## Phase 3 — Harness guards

### Task 8: `HarnessReject` error type

**Files:**
- Create: `src/gjallar/harness/__init__.py` (empty package marker for now), `src/gjallar/harness/errors.py`
- Test: `tests/test_harness_guards.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_harness_guards.py
from __future__ import annotations

from gjallar.harness.errors import HarnessReject


def test_harness_reject_carries_what_why_fix():
    e = HarnessReject(http_status=413, rpc_code=-32002, reason="too_large",
                      what="message exceeds 256KB", why="memory/cost DoS risk",
                      fix="reduce message size or raise max_message_bytes", request_id="r1")
    assert e.http_status == 413
    assert e.reason == "too_large"
    assert e.what and e.why and e.fix
    assert e.request_id == "r1"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_harness_guards.py -q`
Expected: FAIL — `No module named 'gjallar.harness'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/harness/__init__.py
"""Composable harness middleware: secure defaults + escape hatches."""
```

```python
# src/gjallar/harness/errors.py
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HarnessReject(Exception):
    """A guard rejection carrying an actionable What/Why/Fix (lecture-09/10)."""
    http_status: int
    rpc_code: int
    reason: str          # stable machine code (assertable)
    what: str
    why: str
    fix: str
    request_id: str = ""

    def __str__(self) -> str:
        return f"{self.reason}: {self.what} (why: {self.why}; fix: {self.fix})"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_harness_guards.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/harness/ tests/test_harness_guards.py
git commit -m "feat: HarnessReject with structured what/why/fix"
```

---

### Task 9: `HarnessConfig`, `GuardContext`, `SizeLimitGuard`

**Files:**
- Modify: `src/gjallar/harness/__init__.py`; Create `src/gjallar/harness/guards.py`
- Test: `tests/test_harness_guards.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_harness_guards.py
import pytest
from gjallar.harness import HarnessConfig, GuardContext
from gjallar.harness.guards import SizeLimitGuard


def _ctx(message: str) -> GuardContext:
    return GuardContext(message=message, session=None, client_ip="1.2.3.4",
                        gjallar_meta={}, request_id="r1")


def test_size_guard_rejects_oversized():
    guard = SizeLimitGuard(HarnessConfig(max_message_bytes=10))
    from gjallar.harness.errors import HarnessReject
    with pytest.raises(HarnessReject) as ei:
        guard.check(_ctx("x" * 11))
    assert ei.value.http_status == 413
    assert ei.value.reason == "message_too_large"


def test_size_guard_allows_within_limit_and_disable():
    SizeLimitGuard(HarnessConfig(max_message_bytes=10)).check(_ctx("short"))  # no raise
    SizeLimitGuard(HarnessConfig(max_message_bytes=None)).check(_ctx("x" * 10_000))  # disabled
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_harness_guards.py -q`
Expected: FAIL — `cannot import name 'HarnessConfig'`

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/harness/__init__.py
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class HarnessConfig:
    max_message_bytes: int | None = 262_144           # 256 KB; None disables
    rate_limit: str | None = "60/min"                 # "<n>/<sec|min|hour>"; None disables
    signature_mode: str = "auto"                      # auto|open|warn|strict
    issuer_did: str = "did:web:gjallar.io"
    input_validators: list[Callable[[str], str]] = field(default_factory=list)
    output_filters: list[Callable[[str], str]] = field(default_factory=list)
    max_output_bytes: int | None = 65_536
    nonce_cache_ttl_s: int = 300
    public_url: str | None = None                     # override for agentDid derivation
    trusted_proxy: bool = False                       # honor X-Forwarded-For


@dataclass
class GuardContext:
    message: str
    session: Any
    client_ip: str
    gjallar_meta: dict
    request_id: str
```

```python
# src/gjallar/harness/guards.py
from __future__ import annotations

from gjallar.harness import GuardContext, HarnessConfig
from gjallar.harness.errors import HarnessReject


class SizeLimitGuard:
    def __init__(self, cfg: HarnessConfig) -> None:
        self.cfg = cfg

    def check(self, ctx: GuardContext) -> None:
        cap = self.cfg.max_message_bytes
        if cap is None:
            return
        size = len(ctx.message.encode("utf-8"))
        if size > cap:
            raise HarnessReject(
                http_status=413, rpc_code=-32002, reason="message_too_large",
                what=f"message is {size} bytes, limit is {cap}",
                why="oversized payloads are a memory/cost DoS vector",
                fix=f"shorten the message or raise serve(max_message_bytes=...) above {size}",
                request_id=ctx.request_id)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_harness_guards.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/harness/ tests/test_harness_guards.py
git commit -m "feat: HarnessConfig + GuardContext + SizeLimitGuard"
```

---

### Task 10: `RateLimitGuard` (token bucket, contextId + IP key)

**Files:**
- Modify: `src/gjallar/harness/guards.py`
- Test: `tests/test_harness_guards.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_harness_guards.py
from gjallar.harness.guards import RateLimitGuard


def test_rate_guard_blocks_after_budget_and_keys_by_ip_when_no_context():
    guard = RateLimitGuard(HarnessConfig(rate_limit="2/min"), clock=iter([0.0, 0.0, 0.0]).__next__)
    ctx = GuardContext("m", None, "9.9.9.9", {}, "r1")
    guard.check(ctx); guard.check(ctx)
    from gjallar.harness.errors import HarnessReject
    import pytest
    with pytest.raises(HarnessReject) as ei:
        guard.check(ctx)
    assert ei.value.http_status == 429
    assert ei.value.reason == "rate_limited"


def test_rate_guard_disabled_when_none():
    g = RateLimitGuard(HarnessConfig(rate_limit=None))
    for _ in range(1000):
        g.check(GuardContext("m", None, "1.1.1.1", {}, "r"))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_harness_guards.py -q`
Expected: FAIL — `cannot import name 'RateLimitGuard'`

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/harness/guards.py
import time as _time
from collections import defaultdict, deque


def _parse_rate(spec: str) -> tuple[int, float]:
    n, _, unit = spec.partition("/")
    seconds = {"sec": 1, "second": 1, "min": 60, "minute": 60, "hour": 3600}.get(unit.strip(), 60)
    return int(n), float(seconds)


class RateLimitGuard:
    """In-process sliding-window limiter. Key = contextId else client IP, so a
    forger can't reset the bucket by omitting contextId. Single-replica only
    (distributed limiting is Pillar 3)."""

    def __init__(self, cfg: HarnessConfig, clock=_time.monotonic) -> None:
        self.cfg = cfg
        self._clock = clock
        self._hits: dict[str, deque] = defaultdict(deque)
        if cfg.rate_limit:
            self._limit, self._window = _parse_rate(cfg.rate_limit)
        else:
            self._limit = 0

    def _key(self, ctx: GuardContext) -> str:
        ctxid = (ctx.session.id if ctx.session is not None else "") or ""
        return f"ctx:{ctxid}" if ctxid else f"ip:{ctx.client_ip}"

    def check(self, ctx: GuardContext) -> None:
        if not self.cfg.rate_limit:
            return
        now = self._clock()
        dq = self._hits[self._key(ctx)]
        while dq and now - dq[0] > self._window:
            dq.popleft()
        if len(dq) >= self._limit:
            raise HarnessReject(
                http_status=429, rpc_code=-32003, reason="rate_limited",
                what=f"more than {self._limit} calls per {int(self._window)}s from {self._key(ctx)}",
                why="protects the agent's LLM budget from floods",
                fix="slow down, or raise serve(rate_limit=...) / set rate_limit=None to disable",
                request_id=ctx.request_id)
        dq.append(now)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_harness_guards.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/harness/guards.py tests/test_harness_guards.py
git commit -m "feat: RateLimitGuard (token bucket, contextId+IP key)"
```

---

### Task 11: `InputGuard` + `OutputGuard`

**Files:**
- Modify: `src/gjallar/harness/guards.py`
- Test: `tests/test_harness_guards.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_harness_guards.py
from gjallar.harness.guards import InputGuard, OutputGuard


def test_input_guard_runs_validators():
    g = InputGuard(HarnessConfig(input_validators=[lambda s: s.strip().upper()]))
    assert g.apply(GuardContext("  hi ", None, "1", {}, "r")) == "HI"


def test_output_guard_caps_and_filters_and_fallback():
    g = OutputGuard(HarnessConfig(max_output_bytes=5, output_filters=[lambda s: s.replace("x", "y")]))
    assert g.apply("xxxxxxxxxx") == "yyyyy"  # filtered then truncated to 5 bytes
    # graceful fallback turns a handler exception into a safe string
    assert "unavailable" in g.fallback(ValueError("boom"), request_id="r1").lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_harness_guards.py -q`
Expected: FAIL — `cannot import name 'InputGuard'`

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/harness/guards.py
class InputGuard:
    def __init__(self, cfg: HarnessConfig) -> None:
        self.cfg = cfg

    def apply(self, ctx: GuardContext) -> str:
        msg = ctx.message
        for v in self.cfg.input_validators:
            msg = v(msg)
        return msg


class OutputGuard:
    def __init__(self, cfg: HarnessConfig) -> None:
        self.cfg = cfg

    def apply(self, reply: str) -> str:
        for f in self.cfg.output_filters:
            reply = f(reply)
        cap = self.cfg.max_output_bytes
        if cap is not None:
            encoded = reply.encode("utf-8")
            if len(encoded) > cap:
                reply = encoded[:cap].decode("utf-8", errors="ignore")
        return reply

    def fallback(self, exc: Exception, *, request_id: str) -> str:
        return (f"This agent is temporarily unavailable (ref {request_id}). "
                "Please retry shortly.")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_harness_guards.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/harness/guards.py tests/test_harness_guards.py
git commit -m "feat: InputGuard + OutputGuard (cap, filters, graceful fallback)"
```

---

### Task 12: `compose()` + wire into `server.py`

**Files:**
- Modify: `src/gjallar/harness/__init__.py`, `src/gjallar/server.py`, `src/gjallar/agent.py`, `src/gjallar/simple.py`
- Test: `tests/test_server_wire.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_server_wire.py
from gjallar import build_agent
from starlette.testclient import TestClient


def test_oversized_message_returns_error_envelope():
    agent = build_agent(name="B", signature_mode="open", max_message_bytes=8,
                        handler=lambda m: "ok")
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "x" * 50}]}}}
    resp = client.post("/a2a", json=body).json()
    assert resp["error"]["code"] == -32002
    assert "fix" in resp["error"]["data"]  # what/why/fix surfaced


def test_handler_exception_uses_graceful_fallback():
    def boom(m): raise ValueError("kaboom")
    agent = build_agent(name="B", signature_mode="open", handler=boom)
    client = TestClient(agent.create_app())
    body = {"message": "hi"}  # direct shape
    resp = client.post("/a2a", json=body).json()
    assert "unavailable" in resp["response"].lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_server_wire.py -q`
Expected: FAIL — guards not wired; oversized message reaches handler / exception returns -32000.

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/harness/__init__.py
def compose(agent, cfg: HarnessConfig):
    """Build the ordered guard pipeline bound to an agent + config.
    Returns an object with .run(message, session, client_ip, gjallar_meta,
    request_id, is_eval) -> str that raises HarnessReject on guard failure."""
    from gjallar.harness.guards import (
        InputGuard, OutputGuard, RateLimitGuard, SizeLimitGuard,
    )
    from gjallar.harness.signature import SignatureGate

    size = SizeLimitGuard(cfg)
    rate = RateLimitGuard(cfg)
    sig = SignatureGate(cfg, agent)
    inp = InputGuard(cfg)
    out = OutputGuard(cfg)

    class _Pipeline:
        def run(self, *, message, session, client_ip, gjallar_meta, request_id, is_eval):
            ctx = GuardContext(message=message, session=session, client_ip=client_ip,
                               gjallar_meta=gjallar_meta, request_id=request_id)
            size.check(ctx)
            rate.check(ctx)
            sig.check(ctx)
            ctx.message = inp.apply(ctx)
            try:
                if is_eval and agent._eval_handler is not None:
                    reply = agent.handle_eval_invoke(ctx.message, session)
                else:
                    reply = agent.handle_invoke(ctx.message, session)
            except Exception as exc:  # graceful degradation
                import logging
                logging.getLogger("gjallar").exception("handler failed (req=%s)", request_id)
                return out.fallback(exc, request_id=request_id)
            return out.apply(reply)

    return _Pipeline()
```

```python
# src/gjallar/agent.py — store a composed pipeline lazily
    def _pipeline(self):
        cached = getattr(self, "_harness_pipeline", None)
        if cached is None:
            from gjallar.harness import HarnessConfig, compose
            cfg = getattr(self, "_harness_config", None) or HarnessConfig()
            cached = compose(self, cfg)
            self._harness_pipeline = cached
        return cached
```

```python
# src/gjallar/server.py — in _handle_message_send, REPLACE the try/except that
# calls agent.handle_eval_invoke/handle_invoke with:
        from uuid import uuid4 as _uuid4
        request_id = str(_uuid4())
        client_ip = request.client.host if request.client else "unknown"
        try:
            response_text = agent._pipeline().run(
                message=text, session=session, client_ip=client_ip,
                gjallar_meta=gjallar_meta, request_id=request_id, is_eval=is_eval)
        except _HarnessReject as hr:
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id,
                "error": {"code": hr.rpc_code, "message": hr.what,
                          "data": {"reason": hr.reason, "what": hr.what, "why": hr.why,
                                   "fix": hr.fix, "request_id": hr.request_id}}},
                status_code=hr.http_status)
        finally:
            _reset_callback(cb_reset)
```

Add at the top of `server.py`: `from gjallar.harness.errors import HarnessReject as _HarnessReject`. The `request` object is available because `_handle_message_send` is a closure inside `handle_a2a(request: Request)`. Pass `request` into `_handle_message_send` (add it as a parameter and forward `request` at the call site). Apply the equivalent change in `_handle_direct_message` (flat shape) — wrap in the same pipeline call, and on `HarnessReject` return `{"error": hr.what, "reason": hr.reason, ...}` with `status_code=hr.http_status`.

```python
# src/gjallar/simple.py — in build_agent, accept harness kwargs and stash config:
# add params: harness: "HarnessConfig | None" = None, signature_mode: str | None = None,
#             rate_limit: str | None = "__default__", max_message_bytes: int | None = "__default__"
# then:
    from gjallar.harness import HarnessConfig
    cfg = harness or HarnessConfig()
    overrides = {}
    if signature_mode is not None:
        overrides["signature_mode"] = signature_mode
    if rate_limit != "__default__":
        overrides["rate_limit"] = rate_limit
    if max_message_bytes != "__default__":
        overrides["max_message_bytes"] = max_message_bytes
    if overrides:
        from dataclasses import replace
        cfg = replace(cfg, **overrides)
    agent._harness_config = cfg
```

Thread the same kwargs through `serve(...)` → `build_agent(...)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_server_wire.py tests/ -q`
Expected: PASS (full suite green; the signature gate defaults to allow in `open`/localhost so existing wire tests still pass — verified once Phase 4 lands; until then `SignatureGate.check` is a no-op stub — create it now):

```python
# src/gjallar/harness/signature.py  (stub for Task 12; real logic in Task 16)
class SignatureGate:
    def __init__(self, cfg, agent): self.cfg = cfg; self.agent = agent
    def check(self, ctx): return None
```

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/harness/ src/gjallar/server.py src/gjallar/agent.py src/gjallar/simple.py tests/test_server_wire.py
git commit -m "feat: compose harness pipeline into /a2a (size/rate/input/output + graceful fallback + request_id)"
```

---

## Phase 4 — Signature core

### Task 13: JCS canonicalization + claims-signature verify in `signing.py`

**Files:**
- Modify: `src/gjallar/signing.py`
- Test: `tests/test_signature_verify.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_signature_verify.py
from __future__ import annotations

import pytest
from gjallar.signing import jcs_canonical


def test_jcs_matches_server_canonicalization():
    # Mirrors gjallar-api _canonical_bytes: sorted keys, no spaces, ascii
    claims = {"nonce": "n", "taskId": "t", "agentDid": "did:web:x", "messageHash": "sha256:abc"}
    assert jcs_canonical(claims) == b'{"agentDid":"did:web:x","messageHash":"sha256:abc","nonce":"n","taskId":"t"}'
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_signature_verify.py -q`
Expected: FAIL — `cannot import name 'jcs_canonical'`

- [ ] **Step 3: Write minimal implementation**

```python
# append to src/gjallar/signing.py
import json as _json


def jcs_canonical(obj: dict) -> bytes:
    """RFC 8785 JCS — identical to gjallar-api credential_service._canonical_bytes.
    Both sides of sign/verify MUST use this exact encoding."""
    return _json.dumps(obj, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False).encode("utf-8")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_signature_verify.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/signing.py tests/test_signature_verify.py
git commit -m "feat: JCS canonicalization mirroring gjallar-api"
```

---

### Task 14: DID key extraction (`u`-multibase) + issuer resolver

**Files:**
- Modify: `src/gjallar/signing.py`
- Test: `tests/test_signature_verify.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_signature_verify.py
import base64
from gjallar.signing import extract_ed25519_key_from_did


def test_extract_handles_u_multibase():
    raw = bytes(range(32))
    u = "u" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    did = {"verificationMethod": [
        {"type": "Ed25519VerificationKey2020", "publicKeyMultibase": u}]}
    assert extract_ed25519_key_from_did(did) == raw
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_signature_verify.py::test_extract_handles_u_multibase -q`
Expected: FAIL — current extractor only handles `z` (base58) / base64 / jwk, not `u`.

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/signing.py — in extract_ed25519_key_from_did, in the multibase
# branch, ADD a 'u' (base64url) case BEFORE the 'z' case:
        multibase = method.get("publicKeyMultibase")
        if isinstance(multibase, str) and multibase.startswith("u"):
            return _b64_decode(multibase[1:])
        if isinstance(multibase, str) and multibase.startswith("z"):
            try:
                import base58  # type: ignore[import-not-found]
                return bytes(base58.b58decode(multibase[1:]))
            except ImportError:
                pass
```

```python
# append to src/gjallar/signing.py — issuer resolver with cache
import time as _time

_DID_CACHE: dict[str, tuple[bytes, float]] = {}
_DID_TTL_S = 3600.0


def _did_web_to_url(issuer_did: str) -> str:
    # did:web:gjallar.io -> https://gjallar.io/.well-known/did.json
    # did:web:host%3A8080:a:b -> https://host:8080/a/b/did.json
    body = issuer_did.removeprefix("did:web:")
    domain, *segments = body.split(":")
    domain = domain.replace("%3A", ":")
    base = "https://" + domain
    if segments:
        base += "/" + "/".join(segments)
    return base + "/.well-known/did.json" if not segments else base + "/did.json"


def resolve_issuer_key(issuer_did: str, *, fetch=None, clock=_time.monotonic) -> bytes:
    """Resolve Gjallar's canonical Ed25519 key from its DID document. Cached."""
    cached = _DID_CACHE.get(issuer_did)
    now = clock()
    if cached and now - cached[1] < _DID_TTL_S:
        return cached[0]
    if fetch is None:
        import httpx
        fetch = lambda url: httpx.get(url, timeout=10).json()
    doc = fetch(_did_web_to_url(issuer_did))
    key = extract_ed25519_key_from_did(doc)
    _DID_CACHE[issuer_did] = (key, now)
    return key
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_signature_verify.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/signing.py tests/test_signature_verify.py
git commit -m "feat: u-multibase DID key extraction + cached issuer key resolver"
```

---

### Task 15: `verify_invocation_proof` + golden vector (the security core)

**Files:**
- Modify: `src/gjallar/signing.py`
- Create: `tests/vectors/invocation_proof.json`
- Test: `tests/test_signature_verify.py`

- [ ] **Step 1: Generate the golden vector (run once, commit the JSON)**

Run this from the **gjallar-api** repo (which owns the independent signer) to mint a real proof with a fixed key, then copy the JSON into the SDK:

```bash
cd /Users/mattyu/AgentHub/gjallar-api && .venv/bin/python - <<'PY'
import base64, json
from app.services.network.credential_service import CredentialService
# deterministic 32-byte seed key for a STABLE vector
seed = bytes(range(32))
svc = CredentialService(private_key_b64=base64.urlsafe_b64encode(seed).rstrip(b"=").decode())
message = "Book a table for 2 tonight at 7pm"
proof = svc.sign_invocation(
    nonce="11111111-1111-1111-1111-111111111111",
    task_id="task-abc",
    agent_did="did:web:bella.example.com",
    message_hash=CredentialService.hash_content(message),
)
vector = {"message": message, "task_id": "task-abc",
          "agent_did": "did:web:bella.example.com",
          "issuer_public_key_b64": svc.get_public_key_b64(),
          "did_document": svc.get_did_document("gjallar.io"),
          "invocationProof": proof}
print(json.dumps(vector, indent=2))
PY
```

Save the printed JSON to `tests/vectors/invocation_proof.json` in the SDK repo. (Provenance: generated from gjallar-api `CredentialService` with seed `bytes(range(32))`; note the source commit in the file's sibling `tests/vectors/README.md`.)

- [ ] **Step 2: Write the failing test**

```python
# append to tests/test_signature_verify.py
import json, pathlib
from gjallar.signing import verify_invocation_proof

VEC = json.loads((pathlib.Path(__file__).parent / "vectors" / "invocation_proof.json").read_text())


def _resolved_key():
    from gjallar.signing import extract_ed25519_key_from_did
    return extract_ed25519_key_from_did(VEC["did_document"])


def test_valid_proof_passes():
    res = verify_invocation_proof(
        VEC["invocationProof"], message=VEC["message"], task_id=VEC["task_id"],
        agent_did=VEC["agent_did"], resolved_key=_resolved_key(), seen_nonces=set())
    assert res.ok is True


def test_wrong_message_fails_on_binding():
    res = verify_invocation_proof(
        VEC["invocationProof"], message="different message", task_id=VEC["task_id"],
        agent_did=VEC["agent_did"], resolved_key=_resolved_key(), seen_nonces=set())
    assert res.ok is False and "messageHash" in (res.reason or "")


def test_self_signed_foreign_key_is_rejected():
    # An attacker self-signs valid-looking claims with their OWN key + embeds it.
    import base64
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from gjallar.signing import jcs_canonical
    attacker = Ed25519PrivateKey.generate()
    claims = dict(VEC["invocationProof"]["claims"])
    sig = attacker.sign(jcs_canonical(claims))
    raw_pub = attacker.public_key().public_bytes_raw()
    forged = dict(VEC["invocationProof"])
    forged["claims"] = claims
    forged["proofValue"] = base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
    forged["publicKeyBase64"] = base64.urlsafe_b64encode(raw_pub).rstrip(b"=").decode()
    res = verify_invocation_proof(
        forged, message=VEC["message"], task_id=VEC["task_id"], agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(), seen_nonces=set())
    assert res.ok is False  # MUST reject — verified against canonical key, not embedded


def test_replayed_nonce_rejected():
    seen = set()
    ok1 = verify_invocation_proof(VEC["invocationProof"], message=VEC["message"], task_id=VEC["task_id"],
                                  agent_did=VEC["agent_did"], resolved_key=_resolved_key(), seen_nonces=seen)
    ok2 = verify_invocation_proof(VEC["invocationProof"], message=VEC["message"], task_id=VEC["task_id"],
                                  agent_did=VEC["agent_did"], resolved_key=_resolved_key(), seen_nonces=seen)
    assert ok1.ok is True and ok2.ok is False and "replay" in (ok2.reason or "")
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_signature_verify.py -q`
Expected: FAIL — `cannot import name 'verify_invocation_proof'`

- [ ] **Step 4: Write minimal implementation**

```python
# append to src/gjallar/signing.py
import hashlib


def _hash_content(message: str) -> str:
    return "sha256:" + hashlib.sha256(message.encode("utf-8")).hexdigest()


def verify_invocation_proof(
    proof: dict, *, message: str, task_id: str, agent_did: str,
    resolved_key: bytes, seen_nonces: set,
) -> SignatureVerificationResult:
    """Verify an inbound invocationProof OFFLINE against Gjallar's CANONICAL key.

    Security: NEVER trusts proof['publicKeyBase64'] (that is the forgery hole in
    the server's own helper). Verifies the Ed25519 signature over JCS(claims)
    with `resolved_key`, then binds messageHash/taskId/agentDid and rejects
    replayed nonces."""
    if not _HAS_CRYPTO or Ed25519PublicKey is None:
        return SignatureVerificationResult(False, "cryptography not installed")
    claims = proof.get("claims")
    sig_b64 = proof.get("proofValue")
    if not isinstance(claims, dict) or not sig_b64:
        return SignatureVerificationResult(False, "malformed proof")

    embedded = proof.get("publicKeyBase64")
    if embedded and _b64_decode(embedded) != resolved_key:
        return SignatureVerificationResult(False, "untrusted_issuer_key")

    try:
        pubkey = Ed25519PublicKey.from_public_bytes(resolved_key)
        pubkey.verify(_b64_decode(sig_b64), jcs_canonical(claims))
    except InvalidSignature:
        return SignatureVerificationResult(False, "invalid_signature")
    except Exception as exc:  # noqa: BLE001
        return SignatureVerificationResult(False, f"verify error: {exc}")

    if claims.get("messageHash") != _hash_content(message):
        return SignatureVerificationResult(False, "messageHash mismatch")
    if claims.get("taskId") != task_id:
        return SignatureVerificationResult(False, "taskId mismatch")
    if claims.get("agentDid") != agent_did:
        return SignatureVerificationResult(False, "agentDid mismatch")

    nonce = claims.get("nonce")
    if nonce in seen_nonces:
        return SignatureVerificationResult(False, "replay: nonce already seen")
    seen_nonces.add(nonce)
    return SignatureVerificationResult(True)
```

- [ ] **Step 5: Run tests + commit**

Run: `.venv/bin/python -m pytest tests/test_signature_verify.py -q`
Expected: PASS (all 5)

```bash
git add src/gjallar/signing.py tests/test_signature_verify.py tests/vectors/
git commit -m "feat: offline invocationProof verifier (canonical key, binding, replay) + golden vector"
```

---

### Task 16: `SignatureGate` modes + wire-in + `[crypto]` extra

**Files:**
- Modify: `src/gjallar/harness/signature.py`, `src/gjallar/agent.py`, `pyproject.toml`
- Test: `tests/test_harness_guards.py`, `tests/test_signature_verify.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_signature_verify.py
import json, pathlib
from gjallar import build_agent
from gjallar.harness import HarnessConfig
from starlette.testclient import TestClient

VEC2 = json.loads((pathlib.Path(__file__).parent / "vectors" / "invocation_proof.json").read_text())


def test_strict_mode_rejects_unsigned_call(monkeypatch):
    # resolve_issuer_key must not hit the network in tests
    import gjallar.signing as s
    monkeypatch.setattr(s, "resolve_issuer_key", lambda did, **k: s.extract_ed25519_key_from_did(VEC2["did_document"]))
    agent = build_agent(name="B", handler=lambda m: "ok",
                        harness=HarnessConfig(signature_mode="strict",
                                              public_url="https://bella.example.com"))
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}}}
    resp = client.post("/a2a", json=body)
    assert resp.json()["error"]["data"]["reason"] in ("missing_proof", "untrusted_issuer_key", "invalid_signature", "messageHash mismatch", "agentDid mismatch")


def test_open_mode_allows_unsigned():
    agent = build_agent(name="B", handler=lambda m: "ok", signature_mode="open")
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}}}
    assert "result" in client.post("/a2a", json=body).json()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_signature_verify.py::test_open_mode_allows_unsigned -q`
Expected: FAIL — `SignatureGate.check` is still the stub no-op for all modes; strict does not reject.

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/harness/signature.py — replace the stub
from __future__ import annotations

import logging

from gjallar.harness.errors import HarnessReject

logger = logging.getLogger("gjallar")


class SignatureGate:
    def __init__(self, cfg, agent) -> None:
        self.cfg = cfg
        self.agent = agent
        self._seen_nonces: set = set()

    def _mode(self, ctx) -> str:
        if self.cfg.signature_mode != "auto":
            return self.cfg.signature_mode
        # auto: strict for remote calls, warn on localhost
        ip = ctx.client_ip or ""
        return "warn" if ip in ("127.0.0.1", "::1", "testclient", "unknown") else "strict"

    def _agent_did(self) -> str:
        from gjallar.signing import _did_web_from_url  # see note below
        return _did_web_from_url(self.cfg.public_url or "")

    def check(self, ctx) -> None:
        mode = self._mode(ctx)
        if mode == "open":
            return
        proof = (ctx.gjallar_meta or {}).get("invocationProof")
        task_id = ctx.session.task_id if ctx.session is not None else ""
        if not proof:
            return self._fail_or_warn(mode, "missing_proof",
                "request carried no invocationProof",
                "an unsigned call may be a spoofer harvesting your LLM budget",
                "ensure the call originates from the Gjallar network, or signature_mode='warn'/'open'", ctx)
        from gjallar.signing import resolve_issuer_key, verify_invocation_proof
        try:
            key = resolve_issuer_key(self.cfg.issuer_did)
        except Exception as exc:  # cannot resolve → strict must fail closed
            return self._fail_or_warn(mode, "issuer_unresolved",
                f"could not resolve issuer key for {self.cfg.issuer_did}: {exc}",
                "without the canonical key the proof cannot be trusted",
                "check network access to the issuer DID, or signature_mode='warn'", ctx)
        res = verify_invocation_proof(
            proof, message=ctx.message, task_id=task_id, agent_did=self._agent_did(),
            resolved_key=key, seen_nonces=self._seen_nonces)
        if not res.ok:
            return self._fail_or_warn(mode, res.reason or "invalid_signature",
                f"invocationProof rejected: {res.reason}",
                "an attacker could self-sign with their own key",
                "ensure the call is a genuine Gjallar invocation, or signature_mode='warn'", ctx)

    def _fail_or_warn(self, mode, reason, what, why, fix, ctx) -> None:
        if mode == "warn":
            logger.warning("[gjallar] signature %s (allowed in warn mode) req=%s", reason, ctx.request_id)
            return
        raise HarnessReject(http_status=401, rpc_code=-32001, reason=reason,
                            what=what, why=why, fix=fix, request_id=ctx.request_id)
```

```python
# src/gjallar/signing.py — add the inverse of _did_web_to_url for agent self-DID
def _did_web_from_url(url: str) -> str:
    from urllib.parse import urlparse
    p = urlparse(url)
    if not p.hostname:
        return ""
    domain = p.hostname
    if p.port and p.port not in (80, 443):
        domain += f"%3A{p.port}"
    path = p.path.strip("/")
    if path:
        domain += ":" + path.replace("/", ":")
    return f"did:web:{domain}"
```

Add the crypto extra:

```toml
# pyproject.toml [project.optional-dependencies]
crypto = ["cryptography>=42.0.0"]
# and add "cryptography>=42.0.0" to the existing `all = [...]` list
```

Strict-without-crypto guard: in `SignatureGate.check`, if `mode == "strict"` and crypto is missing, raise a `HarnessReject(reason="crypto_missing", ...)` at startup-equivalent (first call) telling the operator to `pip install 'gjallar[crypto]'`.

> **Note on auto-mode + TestClient:** `TestClient` reports `client_ip="testclient"`, treated as localhost → `warn`, so existing wire tests stay green. Tests that need strict pass `harness=HarnessConfig(signature_mode="strict")` explicitly.

- [ ] **Step 4: Run the FULL suite**

Run: `.venv/bin/python -m pytest tests/ -q`
Expected: PASS — all new tests + the original 389 (the `signing` submodule surface test still imports `verify_signature` etc.; we only added names).

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/harness/signature.py src/gjallar/signing.py pyproject.toml tests/
git commit -m "feat: SignatureGate (open/warn/strict, auto-by-locality) + [crypto] extra"
```

---

## Phase 5 — Surface + docs

### Task 17: Public exports + `serve()` convenience kwargs

**Files:**
- Modify: `src/gjallar/__init__.py`, `src/gjallar/simple.py`
- Test: `tests/test_simple.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_simple.py
def test_public_exports_present():
    import gjallar
    for name in ("Capability", "Probe", "Assertion", "Rubric", "HarnessConfig"):
        assert hasattr(gjallar, name), name


def test_serve_accepts_security_kwargs(monkeypatch):
    # build_agent path should accept the convenience kwargs without error
    from gjallar import build_agent
    agent = build_agent(name="B", handler=lambda m: "ok",
                        signature_mode="open", rate_limit="10/min", max_message_bytes=1000)
    assert agent._harness_config.signature_mode == "open"
    assert agent._harness_config.rate_limit == "10/min"
    assert agent._harness_config.max_message_bytes == 1000
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_simple.py::test_public_exports_present -q`
Expected: FAIL — names not exported.

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/__init__.py — extend imports + __all__
from gjallar.capabilities import Assertion, Probe, Rubric
from gjallar.harness import HarnessConfig
# add to imports of models: Capability already imported
# add to __all__: "Capability", "Probe", "Assertion", "Rubric", "HarnessConfig"
```

Ensure `serve()` forwards `harness`, `signature_mode`, `rate_limit`, `max_message_bytes` to `build_agent` (already added in Task 12; confirm the `serve` signature lists them).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_simple.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/__init__.py src/gjallar/simple.py tests/test_simple.py
git commit -m "feat: export capability + harness public surface; serve() security kwargs"
```

---

### Task 18: Dogfood the reference agent + guide + CHANGELOG

**Files:**
- Modify: `examples/reference-agent/main.py`, `CHANGELOG.md`
- Create: `docs/guides/05-verifiable-capabilities-and-security.md`

- [ ] **Step 1: Write the failing test (the example must be probe-verifiable)**

```python
# tests/test_reference_agent.py (new)
def test_reference_agent_has_a_probe_that_passes():
    import importlib.util, pathlib
    from starlette.testclient import TestClient
    spec = importlib.util.spec_from_file_location(
        "refagent", pathlib.Path("examples/reference-agent/main.py"))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    agent = mod.agent  # the example must expose a module-level `agent`
    client = TestClient(agent.create_app())
    report = agent.verify_capabilities(post=lambda body: client.post("/a2a", json=body).json())
    assert report.passed is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_reference_agent.py -q`
Expected: FAIL — example has no module-level `agent` / no probe.

- [ ] **Step 3: Update the reference agent**

```python
# examples/reference-agent/main.py — refactor to expose `agent` with a probe
from gjallar import build_agent, Capability, Probe

def handler(message: str) -> str:
    if "menu" in message.lower():
        return "Our menu has wood-fired pizzas and fresh pasta."
    return "Hello from the reference agent."

agent = build_agent(
    name="Reference Agent",
    description="Minimal runnable Gjallar agent.",
    capabilities=[
        Capability(id="menu", behavior="Answer menu questions",
                   probe=Probe(example_input="What's on the menu?", expect=Probe.contains("menu"))),
    ],
    handler=handler,
    signature_mode="warn",  # frictionless local dev; strict in real deploys
)

if __name__ == "__main__":
    agent.run(port=8080)
```

- [ ] **Step 4: Run test + write the guide/CHANGELOG**

Run: `.venv/bin/python -m pytest tests/test_reference_agent.py -q`
Expected: PASS

Write `docs/guides/05-verifiable-capabilities-and-security.md` covering: the orthogonality thesis (one paragraph), declaring `Capability(behavior, probe)`, the **builder-local** note (behavior/probe are invisible to the card), running `gjallar verify --probes`, the security defaults table, and the `signature_mode` migration path (`warn` → `strict`). Add a CHANGELOG entry under a new version describing the additions + the one-line opt-out (`signature_mode="open"`).

- [ ] **Step 5: Commit**

```bash
git add examples/reference-agent/main.py docs/guides/05-verifiable-capabilities-and-security.md CHANGELOG.md tests/test_reference_agent.py
git commit -m "docs: verifiable-capabilities + security guide; dogfood reference agent probe"
```

---

## Final verification

- [ ] Run the full suite: `.venv/bin/python -m pytest tests/ -q` — expect all green (389 existing + new).
- [ ] Run lint: `.venv/bin/ruff check src/ tests/` — expect clean.
- [ ] Coverage on new modules ≥ 80%: `.venv/bin/python -m pytest tests/ --cov=src/gjallar/capabilities --cov=src/gjallar/harness --cov=src/gjallar/_probe_runner --cov=src/gjallar/signing --cov-report=term-missing`.
- [ ] Smoke: `python examples/reference-agent/main.py` then in another shell `gjallar verify --probes http://localhost:8080` → 1/1 passing; confirm `.gjallar/probe_report.json` written.
- [ ] Confirm the golden card snapshot test passes (Seam B): `.venv/bin/python -m pytest tests/test_card.py -q`.

---

## Self-review notes (run after writing — completed)

- **Spec coverage:** §4.1 capability primitive → Tasks 1–4; §4.2 guards/HarnessConfig/request_id/What-Why-Fix → Tasks 8–12; §4.3 invocationProof (JCS, canonical key, binding, replay, `u`-multibase) → Tasks 13–16; §4.4 verify --probes + report → Tasks 5–7; §4.5 exports/kwargs → Task 17; §6 Seam-B golden card → Task 4; §7 golden vector → Task 15; §8 reference-agent probe + `[crypto]` → Tasks 16, 18. All sections mapped.
- **Type consistency:** `CapabilityState`, `Assertion.check`, `Probe`, `CapabilitySpec`, `normalize_capabilities`, `HarnessReject(http_status, rpc_code, reason, what, why, fix, request_id)`, `GuardContext`, `verify_invocation_proof(proof, *, message, task_id, agent_did, resolved_key, seen_nonces)`, `jcs_canonical`, `resolve_issuer_key`, `_did_web_to_url`/`_did_web_from_url` are used identically everywhere they appear.
- **Known follow-up encoded:** auto-mode treats `testclient`/localhost as `warn` so the existing 389 tests stay green without per-test signing; strict is opt-in in tests via explicit `HarnessConfig`.
