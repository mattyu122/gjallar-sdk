# Wrap On-Ramp (harness-aware wrap + 2 code-SDK targets) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `gjallar wrap` produce verified, harnessed agents (secure defaults + public_url + a verification path) instead of merely connected ones, and add two new code-SDK targets — OpenAI Agents SDK and Claude Agent SDK — so the largest 2025 developer bases join in one command.

**Architecture:** Pure code-generation change. Upgrade the adapter templates in `adapters.py` to emit `define_agent(brain=..., public_url=..., actions=...)` plus the harnessed next-steps, add two new template + detection entries, and update the wrap banner. No runtime, no card/wire change, no Seam B coordination.

**Tech Stack:** Python 3.11+, the existing `gjallar wrap` machinery (`adapters.py`, `wrap_detection.py`, `cli.py`), pytest, `ast.parse` for render validation.

---

## Spec & properties

Implements `docs/superpowers/specs/2026-06-22-wrap-on-ramp-design.md`. Depends on
0.14.0 + 0.15.0 (`define_agent`, `Action`, `Probe`) being on the branch.
**SDK-local — no Seam B gate.** Scaffolded capabilities carry probes (via a
comment), not price, so the card stays clean.

Verified run-APIs (Context7, 2026-06-22):
- **OpenAI Agents SDK:** `from agents import Runner` → `result = await Runner.run(<agent>, message)` → `result.final_output`.
- **Claude Agent SDK:** `from claude_agent_sdk import query, AssistantMessage, TextBlock` → `async for m in query(prompt=message): ...` collecting `TextBlock.text`.

Run all tests: `.venv/bin/python -m pytest tests/ -q` (currently 458; must stay green).

## File structure

```
EDIT  src/gjallar/adapters.py        harness-aware shape for all templates; + OPENAI_AGENTS_TEMPLATE, CLAUDE_AGENT_SDK_TEMPLATE; + 2 ADAPTER_TEMPLATES entries
EDIT  src/gjallar/wrap_detection.py  + detection markers for openai-agents, claude-agent-sdk
EDIT  src/gjallar/cli.py             wrap next-steps banner → verify --probes → publish
EDIT  docs/guides/                   wrap section: harnessed on-ramp + new targets
EDIT  CHANGELOG.md                   0.16.0 entry
NEW   tests/test_wrap_harness.py     render-harness markers + new-target render + detection
```

The shared harness-aware shape every template renders to:

```python
import os
from gjallar import define_agent
{agent_import_block}


async def handler(message: str, session) -> str:
    ...  # framework-specific (unchanged per template)


# Make a capability provable so `gjallar verify --probes` can verify it before you
# publish. Declare it as an Action with a probe, e.g.:
#   from gjallar import Action, Probe
#   actions = [Action(id="reservations", behavior="Book a table",
#                     probe=Probe(example_input="Book for 2 at 7pm",
#                                 expect=Probe.contains("confirm")))]
agent = define_agent(
    name={name},
    description={description},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),  # set to your card URL → strict signature checks
    actions={capabilities},
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
```

---

## Phase 1 — Harness-aware upgrade (existing templates)

### Task 1: Upgrade existing templates + a render-marker test

**Files:**
- Modify: `src/gjallar/adapters.py` (LANGGRAPH_TEMPLATE, CREWAI_TEMPLATE, GOOGLE_ADK_TEMPLATE, GOOGLE_ADK_HANDLER_TEMPLATE, CUSTOM_TEMPLATE, OPENAI_ASSISTANTS_TEMPLATE)
- Test: `tests/test_wrap_harness.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_wrap_harness.py
from __future__ import annotations

import ast

import pytest

from gjallar.adapters import ADAPTER_TEMPLATES


def _render(framework: str) -> str:
    template = ADAPTER_TEMPLATES[framework][0]
    return template.format(
        name=repr("Bella"),
        name_slug="bella",
        description=repr("An agent"),
        industry=repr("restaurant"),
        capabilities=repr(["reservations", "menu"]),
        agent_import_block="# TODO: import your agent\nmy_agent = None",
    )


@pytest.mark.parametrize("framework", sorted(ADAPTER_TEMPLATES))
def test_every_template_is_harness_aware_and_parses(framework: str):
    src = _render(framework)
    ast.parse(src)  # rendered output must be valid Python
    assert "define_agent(" in src
    assert "GJALLAR_PUBLIC_URL" in src
    assert "brain=handler" in src
    assert "serve(" not in src  # upgraded away from the bare serve() shape
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_wrap_harness.py -q`
Expected: FAIL — templates still emit `serve(...)`, no `define_agent`/`GJALLAR_PUBLIC_URL`.

- [ ] **Step 3: Rewrite each template's footer**

For EVERY existing template constant in `adapters.py`, replace the trailing
`serve(name=..., description=..., industry=..., capabilities=..., handler=handler)`
block with the harness-aware footer (and change the import line to
`from gjallar import define_agent`):

```python
# replace `from gjallar import serve` at the top of each template with:
from gjallar import define_agent
```

```python
# replace the trailing serve(...) call in EACH template with:
# Make a capability provable so `gjallar verify --probes` can verify it before you
# publish — declare it as an Action with a probe:
#   from gjallar import Action, Probe
#   actions = [Action(id="reservations", behavior="Book a table",
#                     probe=Probe(example_input="Book for 2 at 7pm",
#                                 expect=Probe.contains("confirm")))]
agent = define_agent(
    name={name},
    description={description},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions={capabilities},
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
```

Ensure each template has `import os` near the top (the LANGGRAPH/CREWAI/CUSTOM
templates may not import it today; add it). Templates that already `import os`
(e.g. OPENAI_ASSISTANTS) need no duplicate.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_wrap_harness.py tests/test_adapters.py -q`
Expected: PASS (incl. existing adapter tests — update any that assert the old
`serve(` text to assert `define_agent(`).

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/adapters.py tests/test_wrap_harness.py
git commit -m "feat: harness-aware wrap templates (define_agent + public_url + verify path)"
```

---

## Phase 2 — New code-SDK targets

### Task 2: OpenAI Agents SDK target

**Files:**
- Modify: `src/gjallar/adapters.py` (new `OPENAI_AGENTS_TEMPLATE` + `ADAPTER_TEMPLATES` entry)
- Modify: `src/gjallar/wrap_detection.py` (detection marker)
- Test: `tests/test_wrap_harness.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_wrap_harness.py
def test_openai_agents_target_renders_and_uses_runner():
    src = _render("openai-agents")
    ast.parse(src)
    assert "from agents import" in src
    assert "Runner.run(" in src
    assert "final_output" in src


def test_detect_openai_agents():
    from gjallar.wrap_detection import detect_frameworks
    import tempfile, pathlib
    d = pathlib.Path(tempfile.mkdtemp())
    (d / "main.py").write_text("from agents import Agent, Runner\nagent = Agent(name='x')\n")
    assert "openai-agents" in detect_frameworks(d)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_wrap_harness.py -k openai_agents -q`
Expected: FAIL — `KeyError: 'openai-agents'` / not detected.

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/adapters.py — new template (place near OPENAI_ASSISTANTS_TEMPLATE)
OPENAI_AGENTS_TEMPLATE = '''\
"""Gjallar deployment adapter for an OpenAI Agents SDK agent.

Wraps an existing `agents.Agent` so it speaks Gjallar. Your agent stays unchanged.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import define_agent
from agents import Runner

{agent_import_block}


async def handler(message: str, session) -> str:
    """Run the agent on the user's message; return the final output text."""
    result = await Runner.run(my_agent, message)
    return result.final_output or "(no response)"


# Make a capability provable so `gjallar verify --probes` can verify it before you
# publish — declare it as an Action with a probe:
#   from gjallar import Action, Probe
#   actions = [Action(id="...", behavior="...",
#                     probe=Probe(example_input="...", expect=Probe.contains("...")))]
agent = define_agent(
    name={name},
    description={description},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions={capabilities},
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''
```

```python
# src/gjallar/adapters.py — add to ADAPTER_TEMPLATES dict:
    "openai-agents": (OPENAI_AGENTS_TEMPLATE, "gjallar_deploy.py", ("openai-agents",)),
```

```python
# src/gjallar/wrap_detection.py — add the import marker + detector, and include it
# in detect_frameworks' result aggregation (mirror _detect_crewai):
_OPENAI_AGENTS_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+agents\b", re.MULTILINE)

def _detect_openai_agents(deps: set[str], src: str) -> bool:
    return "openai-agents" in deps or bool(_OPENAI_AGENTS_IMPORT_RE.search(src))
# then register it in the same place crewai/langgraph are aggregated in detect_frameworks.
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_wrap_harness.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/adapters.py src/gjallar/wrap_detection.py tests/test_wrap_harness.py
git commit -m "feat: wrap target — OpenAI Agents SDK (Runner.run)"
```

---

### Task 3: Claude Agent SDK target

**Files:**
- Modify: `src/gjallar/adapters.py`, `src/gjallar/wrap_detection.py`
- Test: `tests/test_wrap_harness.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_wrap_harness.py
def test_claude_agent_sdk_target_renders_and_collects_text():
    src = _render("claude-agent-sdk")
    ast.parse(src)
    assert "from claude_agent_sdk import" in src
    assert "query(prompt=" in src
    assert "TextBlock" in src


def test_detect_claude_agent_sdk():
    from gjallar.wrap_detection import detect_frameworks
    import tempfile, pathlib
    d = pathlib.Path(tempfile.mkdtemp())
    (d / "main.py").write_text("from claude_agent_sdk import query\n")
    assert "claude-agent-sdk" in detect_frameworks(d)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_wrap_harness.py -k claude -q`
Expected: FAIL — not registered / not detected.

- [ ] **Step 3: Write minimal implementation**

```python
# src/gjallar/adapters.py — new template
CLAUDE_AGENT_SDK_TEMPLATE = '''\
"""Gjallar deployment adapter for a Claude Agent SDK agent.

Wraps the claude_agent_sdk one-shot `query()` so it speaks Gjallar.
"""
# agent: {name_slug}
from __future__ import annotations

import os

from gjallar import define_agent
from claude_agent_sdk import AssistantMessage, TextBlock, query

{agent_import_block}


async def handler(message: str, session) -> str:
    """Stream the one-shot query and collect the assistant's text reply."""
    parts: list[str] = []
    async for msg in query(prompt=message):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    parts.append(block.text)
    return "".join(parts) or "(no response)"


# Make a capability provable so `gjallar verify --probes` can verify it before you
# publish — declare it as an Action with a probe:
#   from gjallar import Action, Probe
#   actions = [Action(id="...", behavior="...",
#                     probe=Probe(example_input="...", expect=Probe.contains("...")))]
agent = define_agent(
    name={name},
    description={description},
    public_url=os.environ.get("GJALLAR_PUBLIC_URL"),
    actions={capabilities},
    brain=handler,
)

if __name__ == "__main__":
    agent.run(port=int(os.environ.get("PORT", "8080")))
'''
```

```python
# src/gjallar/adapters.py — add to ADAPTER_TEMPLATES:
    "claude-agent-sdk": (CLAUDE_AGENT_SDK_TEMPLATE, "gjallar_deploy.py", ("claude-agent-sdk",)),
```

```python
# src/gjallar/wrap_detection.py — add the marker + detector + registration:
_CLAUDE_AGENT_SDK_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+claude_agent_sdk\b", re.MULTILINE)

def _detect_claude_agent_sdk(deps: set[str], src: str) -> bool:
    return "claude-agent-sdk" in deps or bool(_CLAUDE_AGENT_SDK_IMPORT_RE.search(src))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_wrap_harness.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/adapters.py src/gjallar/wrap_detection.py tests/test_wrap_harness.py
git commit -m "feat: wrap target — Claude Agent SDK (query/TextBlock)"
```

---

## Phase 3 — Banner + docs

### Task 4: Harnessed next-steps banner + guide + CHANGELOG

**Files:**
- Modify: `src/gjallar/cli.py` (`_commit_wrap_output` next-steps), `docs/guides/`, `CHANGELOG.md`
- Test: `tests/test_cli.py`

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_cli.py
def test_wrap_banner_points_at_verify_and_publish(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from gjallar import cli
    cli._commit_wrap_output(
        out_path=tmp_path / "gjallar_deploy.py",
        rendered="# x\n", framework="custom", extra_deps=[],
    )
    out = capsys.readouterr().out
    assert "verify --probes" in out
    assert "publish" in out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_cli.py::test_wrap_banner_points_at_verify_and_publish -q`
Expected: FAIL — current banner ends at `gjallar verify`, no `--probes`/`publish`.

- [ ] **Step 3: Update the banner**

```python
# src/gjallar/cli.py — in _commit_wrap_output, replace the "next steps" trailer:
    print(f"  {_BOLD}next:{_RESET}")
    print(f"    1. Open {_BOLD}{out_path}{_RESET}, paste your agent import, add a probe to one Action.")
    print(f"    2. {_DIM}python{_RESET} {out_path}")
    print(f"    3. {_DIM}gjallar verify --probes{_RESET} http://localhost:8080   # prove it works")
    print(f"    4. {_DIM}GJALLAR_PUBLIC_URL=<your-url> gjallar publish{_RESET} <your-url> --email you@biz.com")
    print()
```

- [ ] **Step 4: Run test + docs**

Run: `.venv/bin/python -m pytest tests/test_cli.py -q`
Expected: PASS

Update the wrap guide (the existing wrap doc under `docs/guides/`) to describe the
harnessed on-ramp (wrap → verify --probes → publish) and list the new
`openai-agents` / `claude-agent-sdk` targets. Add a CHANGELOG 0.16.0 entry.

- [ ] **Step 5: Commit**

```bash
git add src/gjallar/cli.py docs/guides/ CHANGELOG.md tests/test_cli.py
git commit -m "docs: harnessed wrap next-steps (verify --probes → publish); new targets"
```

---

## Final verification

- [ ] `.venv/bin/python -m pytest tests/ -q` — all green (458 + new).
- [ ] Every template renders to valid Python: `pytest tests/test_wrap_harness.py -q`.
- [ ] `.venv/bin/ruff check src/gjallar/adapters.py src/gjallar/wrap_detection.py` — clean.
- [ ] Smoke: in a temp dir with `from agents import Agent` in `main.py`, run
  `gjallar wrap --framework openai-agents --no-llm --name X --capabilities a,b`;
  confirm `gjallar_deploy.py` is written, contains `define_agent`/`Runner.run`, and
  `python -c "import ast; ast.parse(open('gjallar_deploy.py').read())"` passes.
- [ ] Confirm `Capability.model_fields == {id,name,description,tags}` still holds
  (this increment touches no models, but the guard is cheap to re-run).

---

## Self-review notes (completed)

- **Spec coverage:** harness-aware templates §3.1 → Task 1; OpenAI Agents SDK §3.2 → Task 2; Claude Agent SDK §3.2 → Task 3; detection §3.3 → Tasks 2-3; banner/docs → Task 4; no-Seam-B property → preserved (probes via comment, no price on card).
- **Type/name consistency:** template key strings `openai-agents` / `claude-agent-sdk` match between `ADAPTER_TEMPLATES`, the extra-deps tuple, and the detection markers. `define_agent(name, description, public_url, actions, brain)` matches the 0.15.0 signature. `Runner.run(...).final_output` and `query(prompt=...)`/`AssistantMessage`/`TextBlock` match the confirmed vendor APIs.
- **Deviation from the spec sketch (intentional):** the probe scaffold is a COMMENT, not a live TODO `Action`. A live Action with placeholder strings would either fake-pass (a false trust signal the harness exists to prevent) or confusingly fail on first run. The comment plus the `verify --probes` banner nudges the operator to add a real probe deliberately.
- **No placeholders:** every code step has real template/detector code; the `agent_import_block` TODO is the operator-facing paste point, not a plan gap.
- **No-code platforms (n8n/Dify/Zapier):** not in this plan — separate track per the spec's non-goals.
```
