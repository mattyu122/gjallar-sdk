# Retire `openai-assistants` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Retire the `openai-assistants` framework key from both SDKs. Asking for it, or running `init` in a project that still calls OpenAI's Assistants API, should explain the 2026-08-26 shutdown and the way forward instead of scaffolding an agent that cannot work.

**Architecture:** One small table of retired keys owns every "this key is gone" message: `_retired_frameworks.py`, ported to Node as `retired-frameworks.ts`. `--framework` loses its argparse `choices`, so a retired key can reach the validator at all. That also makes the existing `http` message reachable for the first time; argparse currently rejects `--framework http` with "invalid choice", exit 2. The old `beta.threads` detector becomes a locator (`find_assistants_api_calls`). If its hits are the project's only agent signal, `init` stops. If a live framework is also found, `init` scaffolds that and prints the hits as a warning.

**Tech Stack:** Python 3.11 stdlib + pytest (pip `gjallar`); TypeScript + vitest, zero runtime dependencies (npm `gjallar-sdk`).

**Spec:** the owner chose "Retire + tombstone" on 2026-09-29; the choices it implies are listed under Design below. Evidence:
- OpenAI's deprecations page (https://developers.openai.com/api/docs/deprecations) gives shutdown 2026-08-26, replaced by the Responses and Conversations APIs.
- OpenAI's migration guide (https://developers.openai.com/api/docs/assistants/migration): assistants are rebuilt by hand as dashboard Prompts, and old IDs cannot be reused.
- A live probe on 2026-09-29 showed every Assistants route returning 404 before any key check. Live routes return 401.

## Global Constraints

- THE ONE RULE (repo CLAUDE.md): Python and TypeScript change together, tests are mirrored in pytest and vitest, and any difference is recorded in `typescript/DESIGN.md`.
- No version bump and no CHANGELOG edit. The 0.31.0 session (worktree `.claude/worktrees/init-eval-llm`, uncommitted) does the single bump and integrates the CHANGELOG paragraph from Task 7.
- No `git commit`, `git push` or publish without the owner's explicit go-ahead. Where this workflow would normally commit, stop and report instead.
- No wire change: cards, `/a2a` shapes, error envelopes and guard defaults stay untouched. This is a CLI and docs change only.
- Shutdown date string: `2026-08-26`. Migration URL: `https://developers.openai.com/api/docs/assistants/migration`.
- Python recipe: `my_agent = Agent(name="support", prompt={"id": "pmpt_..."})`, then `--framework openai-agents`. This needs openai-agents >= 0.22.3. When an Agent has a prompt and no explicit model, the SDK leaves `model` out of the request, so the Prompt's stored model answers (`openai_responses.py:909`).
- Node recipe: `export const supportAgent = new Agent({ name: "support", prompt: { promptId: "pmpt_..." } });`. The Node field is named `promptId`; Python's is `id`.
- Detection stays stdlib-only and forgiving (any failure means no signal), and it keeps the existing budgets: `_MAX_PY_FILES` = 200 and `MAX_SOURCE_FILES` = 200.
- Tests are hermetic: no network, temp directories only.

## Design (decided 2026-09-29)

1. An explicit `--framework openai-assistants`, in any letter case, exits 1 with the retirement message. It never produces argparse's "invalid choice", the generic "unknown framework" line, or npm's "use the Python SDK" redirect.
2. Auto-detection looks for an `openai` dependency plus a non-comment line containing `beta.threads` or `beta.assistants`.
   - If no live framework is detected, `init` exits 1. The message lists each `path:line` (up to 10, then "... and N more"), and says so when the file budget cut the scan short.
   - If a live framework is detected, `init` scaffolds it and prints the same lines as a warning. Today such a half-migrated project is told "multiple frameworks detected", and the suggested choices include the dead key.
   - An explicit `--framework <live key>` skips the scan entirely and is always honoured.
3. `--framework http` keeps its message, which is now reachable. Its guide path is corrected to `docs/protocols/GJALLAR-migration-http-shim.md`, the file's real name. The current mixed-case spelling only resolves on case-insensitive filesystems.
4. Python loses the key's template, registry entry, import block and env key. npm loses its Python-only redirect row.
5. Files already generated with this key cannot be fixed by any release, because OpenAI turned the API off. The docs say so.

**Task order.** The Python flag is retired in the same task that removes the key from the registry (Task 3). A key that is registered and retired at the same time turns `tests/test_cli.py:309` (every registry key must scaffold) and `:968` red. So Tasks 1 and 2 build the table, the messages and the detection alarm without touching `--framework`.

## File Structure

| File | Change | Responsibility |
|---|---|---|
| `src/gjallar/_retired_frameworks.py` | create | retired keys, their messages, the dead-call error and warning text |
| `src/gjallar/cli.py` | modify | `_print_lines`; `_auto_detect_framework` acts on dead calls; `_validate_framework_flag` consults the table; `--framework` drops `choices`; `_print_http_framework_removed_error` moves into the table |
| `src/gjallar/project_detection.py` | modify | `AssistantsApiScan` + `find_assistants_api_calls`; the `openai-assistants` detector goes |
| `src/gjallar/adapters.py`, `_adapter_sources.py`, `_adapter_blocks.py`, `_init_templates.py` | modify | remove the key's registry entry, template, import block and env key |
| `tests/test_retired_frameworks.py` | create | the table, the messages, the real-parser path |
| `tests/test_cli.py`, `tests/test_project_detection.py` | modify | drop the key from lists; locator + `init` refusal/warning tests |
| `README.md`, `docs/guides/07-existing-agents.md`, `docs/guides/README.md` | modify | drop the key; explain the retirement |
| `typescript/src/retired-frameworks.ts` | create | port of `_retired_frameworks.py` with the Node recipe |
| `typescript/src/project-detection.ts` | modify | `AssistantsApiScan`, `findAssistantsApiCalls`, exported `MAX_SOURCE_FILES` |
| `typescript/src/commands/scaffold.ts` | modify | retired check before the Python-only redirect; dead-call refusal/warning |
| `typescript/src/adapters.ts` | modify | drop the `openai-assistants` Python-only row and its mention in the header comment |
| `typescript/tests/scaffoldCommand.test.ts` | modify | mirror the Python tests |
| `typescript/DESIGN.md` | modify | module-map row + accepted deviation (`http` is explained only by Python) |

## Setup (once, before Task 1)

- [ ] **Create this worktree's own environments** (`.venv/` and `node_modules/` are git-ignored):

```bash
cd /Users/mattyu/AgentHub/gjallar-sdk/.claude/worktrees/happy-fermat-de8fbb
uv venv --python 3.11
uv pip install -e ".[dev]"
.venv/bin/python -m pytest tests/ -q
cd typescript && npm ci && npm run typecheck && npm test && cd ..
```

Expected: both suites pass on the unchanged tree. Record the pytest and vitest pass counts. If anything is red, stop and report; do not start from a red baseline.

---

### Task 1: The retired-keys table and its messages (Python)

**Files:**
- Create: `src/gjallar/_retired_frameworks.py`
- Create: `tests/test_retired_frameworks.py`
- Modify: `src/gjallar/project_detection.py` (imports; add `AssistantsApiScan` above `def detect_frameworks(`)

**Interfaces:**
- Produces:
  - `gjallar.project_detection.AssistantsApiScan`, a frozen dataclass: `sites: tuple[tuple[str, int], ...] = ()`, `truncated: bool = False`
  - `gjallar._retired_frameworks.RETIRED_FRAMEWORKS: frozenset[str]`, equal to `{"http", "openai-assistants"}`
  - `retired_framework_error(key: str, *, command: str = "gjallar init") -> list[str]`
  - `assistants_api_error(scan: AssistantsApiScan, *, command: str = "gjallar init") -> list[str]`
  - `assistants_api_warning(scan: AssistantsApiScan) -> list[str]`
  - constants `ASSISTANTS_API_SHUTDOWN` and `ASSISTANTS_MIGRATION_URL`

This task changes no CLI behaviour. `cli.py` keeps its own `http` message until Task 3.

- [ ] **Step 1: Write the failing tests.** Create `tests/test_retired_frameworks.py`:

```python
"""Retired ``--framework`` keys answer with their own explanation.

``http`` went in 0.9.0; ``openai-assistants`` went because OpenAI shut the
Assistants API down on 2026-08-26. The messages live in
``gjallar._retired_frameworks``, and a retired key must reach its message
through the real argparse parser: the ``http`` message was unreachable while
``--framework`` carried argparse ``choices``, and a test that called the
validator directly could not see that.
"""

from __future__ import annotations

from gjallar._retired_frameworks import (
    ASSISTANTS_API_SHUTDOWN,
    ASSISTANTS_MIGRATION_URL,
    RETIRED_FRAMEWORKS,
    assistants_api_error,
    assistants_api_warning,
    retired_framework_error,
)
from gjallar.project_detection import AssistantsApiScan


def _stripped_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines()]


def _message(key: str, command: str = "gjallar init") -> list[str]:
    return _stripped_lines("\n".join(retired_framework_error(key, command=command)))


def test_table_names_both_retired_keys():
    assert RETIRED_FRAMEWORKS == frozenset({"http", "openai-assistants"})


def test_http_message_points_at_the_real_guide():
    lines = _message("http")
    assert "error: --framework http was removed in 0.9.0." in lines
    assert "Full migration guide: docs/protocols/GJALLAR-migration-http-shim.md" in lines


def test_openai_assistants_message_gives_the_way_forward():
    lines = _message("openai-assistants")
    assert any(ASSISTANTS_API_SHUTDOWN in line for line in lines)
    assert 'my_agent = Agent(name="support", prompt={"id": "pmpt_..."})' in lines
    assert "gjallar init --framework openai-agents" in lines
    assert "gjallar init --framework openai" in lines
    assert "gjallar init --framework custom" in lines
    assert f"OpenAI's migration guide: {ASSISTANTS_MIGRATION_URL}" in lines


def test_retired_message_uses_the_callers_command():
    lines = _message("openai-assistants", command="python -m gjallar init")
    assert "python -m gjallar init --framework openai-agents" in lines


def test_assistants_error_lists_sites_then_summarises():
    scan = AssistantsApiScan(
        sites=tuple((f"app/m{i}.py", i) for i in range(1, 13)),
        truncated=True,
    )
    lines = _stripped_lines("\n".join(assistants_api_error(scan)))
    assert "app/m1.py:1" in lines
    assert "app/m10.py:10" in lines
    assert "app/m11.py:11" not in lines
    assert "... and 2 more" in lines
    assert any("stopped after" in line for line in lines)
    assert "gjallar init --framework openai-agents" in lines


def test_assistants_warning_names_each_site():
    scan = AssistantsApiScan(sites=(("old.py", 3),))
    lines = _stripped_lines("\n".join(assistants_api_warning(scan)))
    assert "old.py:3" in lines
    assert any(ASSISTANTS_API_SHUTDOWN in line for line in lines)
```

- [ ] **Step 2: Run the tests; they must fail**

Run: `.venv/bin/python -m pytest tests/test_retired_frameworks.py -q`
Expected: collection error `ModuleNotFoundError: No module named 'gjallar._retired_frameworks'`.

- [ ] **Step 3: Add `AssistantsApiScan` to `src/gjallar/project_detection.py`.** Add `from dataclasses import dataclass` to the stdlib imports, between `from collections.abc import Callable` and `from pathlib import Path`. Then insert this immediately above `def detect_frameworks(`:

```python
@dataclass(frozen=True)
class AssistantsApiScan:
    """Where a project still calls OpenAI's Assistants API.

    ``sites`` holds ``(path relative to the project root, 1-based line)``
    pairs in scan order. ``truncated`` is True when the ``_MAX_PY_FILES``
    budget ran out before the walk did, so a short list means "not found in
    the files read", never "not there".
    """

    sites: tuple[tuple[str, int], ...] = ()
    truncated: bool = False
```

- [ ] **Step 4: Create `src/gjallar/_retired_frameworks.py`**

```python
"""Framework keys ``gjallar init`` no longer accepts, each with its reason.

An operator arriving from old docs, a tutorial or muscle memory gets an
explanation and the way forward instead of the flat "unknown framework"
line. ``cli._validate_framework_flag`` checks this table before the
registry, and ``--framework`` carries no argparse ``choices`` so that a
retired key can reach it at all.

* ``http`` was removed in 0.9.0: the shim ran a second service in front of
  an already-deployed agent.
* ``openai-assistants`` was removed because OpenAI shut the Assistants API
  down on 2026-08-26. Its template drove ``beta.threads`` runs, and every
  one of those calls now returns 404, so a scaffolded agent could neither
  register nor finish a task. ``init`` also refuses, or warns, when a
  project still makes those calls: see
  ``project_detection.find_assistants_api_calls``.
"""

from __future__ import annotations

from collections.abc import Callable

from gjallar.adapters import SUPPORTED_FRAMEWORKS
from gjallar.project_detection import _MAX_PY_FILES, AssistantsApiScan

ASSISTANTS_API_SHUTDOWN = "2026-08-26"
ASSISTANTS_MIGRATION_URL = "https://developers.openai.com/api/docs/assistants/migration"

# Dead call sites listed before the rest are summarised as "... and N more".
_MAX_LISTED_SITES = 10


def _http_error(command: str) -> list[str]:
    return [
        "  error: --framework http was removed in 0.9.0.",
        "",
        "     The HTTP shim created a SECOND service that proxied to your",
        "     already-deployed agent. Doubled infra surface, added 50-100ms",
        "     per invoke for no architectural benefit. Migrate to one of:",
        "",
        "     1. Mount Gjallar routes into your existing FastAPI app:",
        "          from gjallar import build_agent",
        "          app.mount('/gjallar', build_agent(...).create_app())",
        "",
        "     2. Implement the Gjallar spec in your existing language (2 HTTP",
        "        routes, no Python dependency required):",
        "          run `gjallar spec` to print the spec, or see",
        "          docs/protocols/GJALLAR-spec.md",
        "",
        "     3. Use a framework-native template:",
        f"          {command} --framework <{'|'.join(sorted(SUPPORTED_FRAMEWORKS))}>",
        "",
        "     Full migration guide: docs/protocols/GJALLAR-migration-http-shim.md",
    ]


def _assistants_ways_forward(command: str) -> list[str]:
    return [
        "     Ways forward:",
        "",
        "     1. Rebuild the assistant as a Prompt in the OpenAI dashboard",
        "        (OpenAI's own migration path; old asst_ IDs cannot be reused),",
        "        then wrap it with the OpenAI Agents SDK:",
        "          from agents import Agent",
        '          my_agent = Agent(name="support", prompt={"id": "pmpt_..."})',
        f"          {command} --framework openai-agents",
        "",
        "     2. Let the generated file be the whole agent, with no agent of",
        "        your own:",
        f"          {command} --framework openai",
        "",
        "     3. Anything else:",
        f"          {command} --framework custom",
        "",
        f"     OpenAI's migration guide: {ASSISTANTS_MIGRATION_URL}",
    ]


def _openai_assistants_error(command: str) -> list[str]:
    return [
        "  error: --framework openai-assistants was removed. OpenAI shut the",
        f"  Assistants API down on {ASSISTANTS_API_SHUTDOWN}, and every call the template",
        "  made now returns 404, so an agent built on it can neither register",
        "  nor finish a task.",
        "",
        *_assistants_ways_forward(command),
    ]


_RETIRED: dict[str, Callable[[str], list[str]]] = {
    "http": _http_error,
    "openai-assistants": _openai_assistants_error,
}

RETIRED_FRAMEWORKS: frozenset[str] = frozenset(_RETIRED)


def retired_framework_error(key: str, *, command: str = "gjallar init") -> list[str]:
    """The explanation for a retired ``--framework`` key, one printed line per item."""
    return _RETIRED[key](command)


def _site_lines(scan: AssistantsApiScan) -> list[str]:
    lines = [f"       {path}:{line}" for path, line in scan.sites[:_MAX_LISTED_SITES]]
    hidden = len(scan.sites) - _MAX_LISTED_SITES
    if hidden > 0:
        lines.append(f"       ... and {hidden} more")
    if scan.truncated:
        lines.append(f"       (stopped after {_MAX_PY_FILES} files; there may be more)")
    return lines


def assistants_api_error(scan: AssistantsApiScan, *, command: str = "gjallar init") -> list[str]:
    """Why ``init`` refuses a project whose only agent calls the Assistants API."""
    return [
        "  error: this project calls OpenAI's Assistants API, which OpenAI shut",
        f"  down on {ASSISTANTS_API_SHUTDOWN}. Those calls now return 404, so the agent",
        "  is already down, and there is no gjallar template left to wrap it:",
        "",
        *_site_lines(scan),
        "",
        *_assistants_ways_forward(command),
    ]


def assistants_api_warning(scan: AssistantsApiScan) -> list[str]:
    """Printed beside a live framework: these leftover lines will fail."""
    return [
        f"  warning: OpenAI shut the Assistants API down on {ASSISTANTS_API_SHUTDOWN};",
        "  these lines still call it and now return 404:",
        *_site_lines(scan),
    ]
```

- [ ] **Step 5: Run the tests; they must pass**

Run: `.venv/bin/python -m pytest tests/test_retired_frameworks.py -q`, then the whole suite with `.venv/bin/python -m pytest tests/ -q`, then `.venv/bin/ruff check src/gjallar/_retired_frameworks.py src/gjallar/project_detection.py tests/test_retired_frameworks.py && .venv/bin/ruff format --check src/gjallar/_retired_frameworks.py src/gjallar/project_detection.py tests/test_retired_frameworks.py`
Expected: all pass. If `ruff format --check` lists one of these files, run `.venv/bin/ruff format` on it and re-check.

- [ ] **Step 6: Stop without committing.** Report the diff (`git diff --stat` plus `git status --short`) and the test output.

---

### Task 2: Dead Assistants calls stop or warn during detection (Python)

**Files:**
- Modify: `src/gjallar/project_detection.py`: docstring line 13, regex at lines 368-370, delete `_detect_openai_assistants` (399-405) and its `_DETECTORS` entry (426), add `find_assistants_api_calls` after `detect_frameworks`
- Modify: `src/gjallar/cli.py`: imports, a new `_print_lines`, and `_auto_detect_framework` (267-311)
- Modify: `docs/guides/07-existing-agents.md:104-108` (detection prose)
- Test: `tests/test_project_detection.py`: imports, lines 69-90, 368-392, and new tests

**Interfaces:**
- Consumes: `AssistantsApiScan`, `assistants_api_error` and `assistants_api_warning` from Task 1
- Produces:
  - `gjallar.project_detection.find_assistants_api_calls(root: Path) -> AssistantsApiScan`
  - `gjallar.cli._print_lines(lines: list[str]) -> None`

- [ ] **Step 1: Write the failing tests**

In `tests/test_project_detection.py`, extend the `from gjallar.project_detection import (...)` block to import `_DETECTORS`, `AssistantsApiScan`, `detect_adk_handler_shape`, `detect_frameworks` and `find_assistants_api_calls`.

Replace `test_openai_assistants_requires_beta_threads_usage` and `test_openai_assistants_detected_when_beta_threads_used` (lines 69-90) with:

```python
def test_assistants_api_usage_is_no_longer_a_framework(tmp_path):
    """OpenAI shut the Assistants API down on 2026-08-26, so ``beta.threads``
    usage marks code to report as dead, not a template to pick."""
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "assistant.py").write_text(
        "from openai import AsyncOpenAI\n"
        "client = AsyncOpenAI()\n"
        "thread = await client.beta.threads.create()\n"
    )
    assert detect_frameworks(tmp_path) == []
    assert find_assistants_api_calls(tmp_path) == AssistantsApiScan(sites=(("assistant.py", 3),))


def test_assistants_api_scan_needs_the_openai_dependency(tmp_path):
    (tmp_path / "notes.py").write_text("client.beta.threads.create()\n")
    assert find_assistants_api_calls(tmp_path) == AssistantsApiScan()


def test_assistants_api_scan_skips_comment_lines(tmp_path):
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "agent.py").write_text(
        "# we used to call client.beta.threads.create() here\n"
        "client.chat.completions.create(model='gpt-4o-mini', messages=[])\n"
    )
    assert find_assistants_api_calls(tmp_path).sites == ()


def test_assistants_api_scan_says_when_the_file_budget_ran_out(tmp_path, monkeypatch):
    monkeypatch.setattr("gjallar.project_detection._MAX_PY_FILES", 2)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x = 1\n")
    assert find_assistants_api_calls(tmp_path).truncated is True
```

In the test at lines 368-392, replace the comment

```python
    # Source has assistants + bedrock-agent-runtime usage. Should still
    # contribute to detection since deps alone won't satisfy the openai-
    # assistants + bedrock detectors (they require src signal too).
```

with

```python
    # Source has bedrock-agent-runtime usage, which the bedrock detector needs
    # on top of the boto3 dep. The beta.threads line fires no detector any
    # more: OpenAI shut the Assistants API down (find_assistants_api_calls).
```

and delete the `"openai-assistants",` line from the expected set.

Directly after `test_no_detector_targets_a_choose_only_framework`, add:

```python
def test_every_detector_names_a_registry_key():
    """``cmd_init`` looks a detected key up in ADAPTER_TEMPLATES, so a detector
    whose key left the registry would crash ``gjallar init`` with KeyError."""
    assert {name for name, _ in _DETECTORS} <= set(SUPPORTED_FRAMEWORKS)
```

After `test_cmd_init_refuses_to_guess_on_ambiguous_detection` (the test that ends with `assert "google-adk" in out and "langgraph" in out`), add:

```python
def test_cmd_init_refuses_when_the_only_agent_is_the_assistants_api(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "assistant.py").write_text(
        "from openai import AsyncOpenAI\n"
        "client = AsyncOpenAI()\n"
        "thread = await client.beta.threads.create()\n"
    )
    assert cli.cmd_init(_args()) == 1
    assert not (tmp_path / "gjallar_deploy.py").exists()
    out = capsys.readouterr().out
    assert "assistant.py:3" in out
    assert "2026-08-26" in out
    assert "gjallar init --framework openai-agents" in out


def test_cmd_init_wraps_the_live_framework_and_warns_about_dead_calls(
    tmp_path, monkeypatch, capsys
):
    """Half-migrated: an Agents SDK agent beside leftover Assistants calls.
    Before this change both detectors fired, and the ambiguity error offered
    the dead key as a choice."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\nopenai-agents>=0.2\n")
    (tmp_path / "old_assistant.py").write_text("client.beta.threads.create()\n")
    assert cli.cmd_init(_args()) == 0
    assert "Runner.run" in (tmp_path / "gjallar_deploy.py").read_text()
    out = capsys.readouterr().out
    assert "detected: openai-agents" in out
    assert "old_assistant.py:1" in out
    assert "multiple frameworks detected" not in out


def test_cmd_init_explicit_framework_skips_the_assistants_scan(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("openai>=1.50\n")
    (tmp_path / "assistant.py").write_text("client.beta.threads.create()\n")
    assert cli.cmd_init(_args(framework="custom")) == 0
    assert (tmp_path / "gjallar_deploy.py").exists()
    assert "assistant.py:1" not in capsys.readouterr().out
```

- [ ] **Step 2: Run the tests; they must fail**

Run: `.venv/bin/python -m pytest tests/test_project_detection.py -q`
Expected: an ImportError on `find_assistants_api_calls`.

- [ ] **Step 3: Turn the detector into a locator in `src/gjallar/project_detection.py`**

Replace docstring line 13, ``* ``openai-assistants`` — ``openai`` dep AND ``beta.threads``/``beta.assistants`` usage``, with:

```
* ``beta.threads`` / ``beta.assistants`` — no longer a framework. OpenAI shut
                        the Assistants API down on 2026-08-26;
                        ``find_assistants_api_calls`` reports those lines so
                        ``init`` can say the agent is down instead of wrapping it.
```

Replace the regex block at lines 368-370:

```python
# beta.threads/beta.assistants are method-chain accesses on an OpenAI client
# object — ``\b`` boundaries reject things like ``my_beta.threadsx``.
_OPENAI_ASSISTANTS_USAGE_RE = re.compile(r"\bbeta\.(?:threads|assistants)\b")
```

with:

```python
# The Assistants surface of an ``openai`` client: method-chain accesses such
# as ``client.beta.threads``, where ``\b`` rejects ``my_beta.threadsx``. OpenAI
# shut the API down on 2026-08-26, so a match is dead code to report
# (find_assistants_api_calls), not a framework to detect.
_ASSISTANTS_API_USAGE_RE = re.compile(r"\bbeta\.(?:threads|assistants)\b")
```

Delete the whole `def _detect_openai_assistants(deps: set[str], src: str) -> bool:` function, and the line `    ("openai-assistants", _detect_openai_assistants),` from `_DETECTORS`.

Insert this after the end of `detect_frameworks`, above the `# ---` rule line that opens the `# Workspace / monorepo detection` banner:

```python
def find_assistants_api_calls(root: Path) -> AssistantsApiScan:
    """Every non-comment line under ``root`` that calls OpenAI's Assistants API.

    The retired ``openai-assistants`` detector's signal, an ``openai``
    dependency AND ``beta.threads`` / ``beta.assistants`` in source, now
    recorded by line: the answer is "this code is down", and the operator
    needs the lines to act on it. Same walk, budget and forgiveness as
    ``detect_frameworks``: any failure means "no signal".
    """
    try:
        if "openai" not in _collect_deps(root):
            return AssistantsApiScan()
    except Exception:
        logger.debug("dep collection failed under %s", root, exc_info=True)
        return AssistantsApiScan()

    sites: list[tuple[str, int]] = []
    truncated = False
    try:
        # One file past the budget tells "stopped early" from "read them all".
        for index, path in enumerate(_iter_py_files(root, _MAX_PY_FILES + 1)):
            if index == _MAX_PY_FILES:
                truncated = True
                break
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            for lineno, line in enumerate(text.splitlines(), start=1):
                if not line.lstrip().startswith("#") and _ASSISTANTS_API_USAGE_RE.search(line):
                    sites.append((rel, lineno))
    except Exception:
        logger.debug("assistants scan failed under %s", root, exc_info=True)
    return AssistantsApiScan(sites=tuple(sites), truncated=truncated)
```

- [ ] **Step 4: Act on the scan in `src/gjallar/cli.py`**

(a) Add this import directly below `from gjallar._api_base import _api_base as _resolve_api_base` (line 44). That position keeps ruff's import order, because `_api_base` < `_retired_frameworks` < `_term`:

```python
from gjallar._retired_frameworks import assistants_api_error, assistants_api_warning
```

(b) Add `find_assistants_api_calls,` to the `from gjallar.project_detection import (...)` block.

(c) Insert directly above `def _validate_framework_flag(`:

```python
def _print_lines(lines: list[str]) -> None:
    """Print a pre-formatted block between blank lines."""
    print()
    for line in lines:
        print(line)
    print()
```

(d) In `_auto_detect_framework`, add this paragraph to the end of the docstring:

```
    A project that still calls OpenAI's Assistants API (shut down on
    2026-08-26) is refused when that is its only agent signal, and warned
    about beside a live framework.
```

Then replace:

```python
    detected = detect_frameworks(root)
    if len(detected) > 1:
```

with:

```python
    detected = detect_frameworks(root)
    dead_calls = find_assistants_api_calls(root)
    if dead_calls.sites and not detected:
        # The only agent here calls an API OpenAI removed. Wrapping it in
        # ``custom`` would hide that the operator's agent is already down.
        _print_lines(assistants_api_error(dead_calls, command=command))
        return 1
    if dead_calls.sites:
        _print_lines(assistants_api_warning(dead_calls))
    if len(detected) > 1:
```

- [ ] **Step 5: Update the detection prose in `docs/guides/07-existing-agents.md:104-108`.** Replace:

```
Framework detection is signal-driven, not guesswork: it distinguishes
`langgraph` from plain `langchain`, requires the OpenAI *Assistants* surface
rather than just the `openai` package, and narrows Bedrock to the
`bedrock-agent-runtime` client. Detection failing never blocks the scaffold —
it falls back to `custom`.
```

with:

```
Framework detection is signal-driven, not guesswork: it distinguishes
`langgraph` from plain `langchain`, never counts the `openai` package alone as
a framework, and narrows Bedrock to the `bedrock-agent-runtime` client.
Detection failing never blocks the scaffold — it falls back to `custom`.

One signal stops it instead: code that calls OpenAI's Assistants API
(`beta.threads` / `beta.assistants`), which OpenAI shut down on 2026-08-26.
If that is the only agent in the project, `init` lists those lines and the way
forward rather than wrapping code that can no longer answer. Beside a live
framework it scaffolds that framework and lists the lines as a warning.
```

- [ ] **Step 6: Run the tests; they must pass**

Run: `.venv/bin/python -m pytest tests/ -q`, then `.venv/bin/ruff check src/gjallar/cli.py src/gjallar/project_detection.py tests/test_project_detection.py && .venv/bin/ruff format --check src/gjallar/cli.py src/gjallar/project_detection.py tests/test_project_detection.py`
Expected: all pass. If `ruff format --check` lists one of these files, run `.venv/bin/ruff format` on it and re-check.

- [ ] **Step 7: Stop without committing.** Report the diff and the test output.

---

### Task 3: Retire the key from the Python CLI and registry

Earlier tasks shifted line numbers in `cli.py`, so find each edit below by the quoted text.

**Files:**
- Modify: `src/gjallar/cli.py`: the `_retired_frameworks` import; delete `_print_http_framework_removed_error`; rewrite `_validate_framework_flag`; the `--framework` argument of the `init` parser
- Modify: `src/gjallar/_adapter_sources.py`: delete `OPENAI_ASSISTANTS_TEMPLATE` and add a note; fix the path case in the `HTTP_TEMPLATE` note
- Modify: `src/gjallar/adapters.py`, `src/gjallar/_adapter_blocks.py`, `src/gjallar/_init_templates.py`
- Modify: `tests/test_cli.py`: the http test's docstring and assertion, `test_supported_frameworks_does_not_include_http`'s docstring, and the list at line 968
- Modify: `tests/test_retired_frameworks.py`: the import block, an `_init` helper, and the parser and "offered nowhere" tests
- Modify: `README.md`, `docs/guides/07-existing-agents.md` (the table row), `docs/guides/README.md`

**Interfaces:**
- Consumes: `RETIRED_FRAMEWORKS` and `retired_framework_error` (Task 1); `_print_lines` (Task 2)
- Produces: `SUPPORTED_FRAMEWORKS` and `ADAPTER_TEMPLATES` without `openai-assistants`; `--framework` without argparse `choices`

- [ ] **Step 1: Write the failing tests.** In `tests/test_retired_frameworks.py`, replace the import block (everything from `from __future__ import annotations` down to `from gjallar.project_detection import AssistantsApiScan`) with this block, which is in ruff's import order:

```python
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from gjallar import cli
from gjallar._adapter_blocks import _AGENT_IMPORT_FALLBACK_BLOCKS
from gjallar._init_templates import FRAMEWORK_ENV_KEYS
from gjallar._retired_frameworks import (
    ASSISTANTS_API_SHUTDOWN,
    ASSISTANTS_MIGRATION_URL,
    RETIRED_FRAMEWORKS,
    assistants_api_error,
    assistants_api_warning,
    retired_framework_error,
)
from gjallar.adapters import ADAPTER_TEMPLATES, SUPPORTED_FRAMEWORKS
from gjallar.project_detection import AssistantsApiScan
```

Add this helper directly below `_message`:

```python
def _init(tmp_path: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    """Run ``gjallar init`` exactly as an operator would, argparse included."""
    return subprocess.run(
        [sys.executable, "-m", "gjallar", "init", "--name", "Probe", "--dry-run", *argv],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
```

Append these tests at the end of the file:

```python
def test_http_message_reaches_the_operator_through_argparse(tmp_path):
    result = _init(tmp_path, "--framework", "http")
    assert result.returncode == 1, result.stderr
    assert "invalid choice" not in result.stderr
    assert "removed in 0.9.0" in result.stdout
    assert "docs/protocols/GJALLAR-migration-http-shim.md" in result.stdout
    assert list(tmp_path.iterdir()) == []


def test_openai_assistants_flag_explains_the_shutdown(tmp_path):
    result = _init(tmp_path, "--framework", "openai-assistants")
    assert result.returncode == 1, result.stderr
    lines = _stripped_lines(result.stdout)
    assert any(ASSISTANTS_API_SHUTDOWN in line for line in lines)
    assert "gjallar init --framework openai-agents" in lines
    assert f"OpenAI's migration guide: {ASSISTANTS_MIGRATION_URL}" in lines
    assert list(tmp_path.iterdir()) == []


def test_retired_keys_are_matched_case_insensitively(capsys):
    assert cli._validate_framework_flag("OpenAI-Assistants") == 1
    assert ASSISTANTS_API_SHUTDOWN in capsys.readouterr().out


def test_unknown_key_still_gets_the_generic_line(capsys):
    assert cli._validate_framework_flag("nope") == 1
    assert "unknown framework 'nope'" in capsys.readouterr().out


@pytest.mark.parametrize("key", sorted(RETIRED_FRAMEWORKS))
def test_retired_key_is_offered_nowhere(key):
    assert key not in SUPPORTED_FRAMEWORKS
    assert key not in ADAPTER_TEMPLATES
    assert key not in _AGENT_IMPORT_FALLBACK_BLOCKS
    assert key not in FRAMEWORK_ENV_KEYS
```

- [ ] **Step 2: Run the tests; they must fail**

Run: `.venv/bin/python -m pytest tests/test_retired_frameworks.py -q`
Expected failures:
- the http parser test: exit 2, with "invalid choice" in stderr
- the openai-assistants parser test: exit 0, because it still scaffolds
- the case-insensitive test: the validator returns the key
- `test_retired_key_is_offered_nowhere[openai-assistants]`

- [ ] **Step 3: Retire both flags in `src/gjallar/cli.py`**

(a) Change the Task 2 import line `from gjallar._retired_frameworks import assistants_api_error, assistants_api_warning` to:

```python
from gjallar._retired_frameworks import (
    RETIRED_FRAMEWORKS,
    assistants_api_error,
    assistants_api_warning,
    retired_framework_error,
)
```

(b) Delete the whole of `def _print_http_framework_removed_error() -> None:`, docstring and body. Keep `_print_lines` from Task 2.

(c) Replace the whole of `_validate_framework_flag` with:

```python
def _validate_framework_flag(raw: str) -> str | int:
    """Normalise an explicit ``--framework`` value, or return an exit code.

    A retired key (``http``, ``openai-assistants``) gets its own explanation
    from ``_retired_frameworks`` rather than the flat "unknown framework" line
    that would hide WHY it went away. ``--framework`` has no argparse
    ``choices`` precisely so that a retired key reaches this function.
    """
    framework = raw.lower()
    if framework in RETIRED_FRAMEWORKS:
        _print_lines(retired_framework_error(framework))
        return 1
    if framework not in ADAPTER_TEMPLATES:
        print(
            f"  error: unknown framework '{framework}'. "
            f"Supported: {', '.join(SUPPORTED_FRAMEWORKS)}"
        )
        return 1
    return framework
```

(d) In the `init` parser, replace:

```python
        p.add_argument(
            "--framework",
            choices=sorted(SUPPORTED_FRAMEWORKS),
            help=f"which template to write (default: auto-detect, else '{DEFAULT_INIT_FRAMEWORK}')",
        )
```

with:

```python
        # No ``choices=``: argparse would answer a retired key such as
        # ``http`` or ``openai-assistants`` with a bare "invalid choice"
        # before _validate_framework_flag could explain what replaced it.
        # The metavar prints the live keys exactly as ``choices`` used to.
        p.add_argument(
            "--framework",
            metavar="{" + ",".join(sorted(SUPPORTED_FRAMEWORKS)) + "}",
            help=f"which template to write (default: auto-detect, else '{DEFAULT_INIT_FRAMEWORK}')",
        )
```

(Changed during review. The first version listed the keys in the help prose, which argparse wraps, splitting `claude-agent-sdk` and `google-adk-handler` across lines. The brace metavar is one token that argparse never wraps, so `--help` looks exactly as it did before this change.)

- [ ] **Step 4: Fix the http guide path and the tests that describe the old wiring**

`src/gjallar/_adapter_sources.py`, in the `HTTP_TEMPLATE` note (line 403): change ``# See ``docs/protocols/Gjallar-migration-http-shim.md`` for migration`` to ``# See ``docs/protocols/GJALLAR-migration-http-shim.md`` for migration``.

`tests/test_cli.py`, in `test_framework_http_removed_helpful_error`'s docstring: replace

```python
    Anti-regression: do NOT delete ``_print_http_framework_removed_error``
    or its early-exit call site in ``_validate_framework_flag``. The helpful
    error is the migration story for the foreseeable future.
```

with

```python
    Anti-regression: do NOT drop ``http`` from
    ``_retired_frameworks.RETIRED_FRAMEWORKS`` or the retired-key check in
    ``_validate_framework_flag``. The helpful error is the migration story
    for the foreseeable future; tests/test_retired_frameworks.py drives the
    same message through the real parser.
```

and change `assert "Gjallar-migration-http-shim.md" in out` to `assert "GJALLAR-migration-http-shim.md" in out`.

`tests/test_cli.py`, in `test_supported_frameworks_does_not_include_http`: replace

```python
    """0.9.0 dropped ``http`` from ``SUPPORTED_FRAMEWORKS``. The CLI
    --framework argparse choices use this tuple, so leaking ``http``
    back in would silently reactivate the removed flag."""
```

with

```python
    """0.9.0 dropped ``http`` from ``SUPPORTED_FRAMEWORKS``. ``init``
    renders from ADAPTER_TEMPLATES, so leaking ``http`` back in would
    silently reactivate the removed flag."""
```

- [ ] **Step 5: Remove the key from the registry**

`src/gjallar/_adapter_sources.py`: delete everything from `OPENAI_ASSISTANTS_TEMPLATE = '''\` through its closing `'''` (currently lines 263-321), and put this in its place:

```python
# NOTE: ``OPENAI_ASSISTANTS_TEMPLATE`` was removed when OpenAI shut the
# Assistants API down (2026-08-26). It wrapped an existing assistant through
# ``beta.threads`` runs, and every one of those calls now returns 404.
# ``--framework openai-assistants`` explains the way forward; see
# gjallar/_retired_frameworks.py.
```

`src/gjallar/adapters.py`:
- delete the docstring line `  - openai-assistants   : OpenAI Assistants API (beta.threads)`
- delete the import line `    OPENAI_ASSISTANTS_TEMPLATE,`
- delete the registry entry:

```python
    "openai-assistants": (
        OPENAI_ASSISTANTS_TEMPLATE,
        "gjallar_deploy.py",
        ("openai",),
    ),
```

- insert directly under the existing `# NOTE: ``"http"`` was removed in 0.9.0 ...` comment block:

```python
    # NOTE: ``"openai-assistants"`` was removed when OpenAI shut the
    # Assistants API down on 2026-08-26: every call its template made now
    # returns 404. No release can revive files generated from it; asking for
    # the key explains the way forward (_retired_frameworks.py).
```

`src/gjallar/_adapter_blocks.py`: delete the six-line `"openai-assistants": ( ... ),` entry (lines 88-93).

`src/gjallar/_init_templates.py`: delete the line `    "openai-assistants": ("OPENAI_API_KEY",),`.

`tests/test_cli.py:968`: change the list to `["google-adk", "langgraph", "crewai", "bedrock", "custom"],`.

- [ ] **Step 6: Update the docs that the registry test locks, plus the prose**

`README.md:21`: change `(ADK / LangGraph / CrewAI / OpenAI Assistants / …)` to `(ADK / LangGraph / CrewAI / OpenAI Agents SDK / …)`.

`README.md`: delete the table row `| \`openai-assistants\`  | OpenAI Assistants API (\`beta.threads\`)            |`.

`README.md`: after the paragraph that ends `working; only the CLI flag was removed.)`, add a blank line and then:

```
(`openai-assistants` is gone too, for a different reason: OpenAI shut the
Assistants API down on 2026-08-26, so files generated from it fail every
task and no release can revive them. Asking for it — or running `init` in a
project that still calls `beta.threads` — lists those calls and the way
forward, usually rebuilding the assistant as a dashboard Prompt and wrapping
it with `--framework openai-agents`.)
```

`docs/guides/07-existing-agents.md`: delete the table row `| \`openai-assistants\` | \`openai\` + \`beta.threads\` (OpenAI Assistants API) |`. Find it by its text, since Task 2 moved it down.

`docs/guides/README.md:270`: change `Assistants / Bedrock / generic HTTP service, don't start over. One command` to `Agents SDK / Bedrock / generic HTTP service, don't start over. One command`.

- [ ] **Step 7: Run the whole Python suite and lint**

Run: `.venv/bin/python -m pytest tests/ -q && .venv/bin/ruff check . && .venv/bin/ruff format --check .`
Expected: all pass. `tests/test_docs_sync.py` confirms both tables match the registry. If `ruff format --check` lists files this plan touched, run `.venv/bin/ruff format <those files>` and re-check.

Then run `grep -rn "openai-assistants\|OPENAI_ASSISTANTS\|_print_http_framework_removed_error\|Gjallar-migration-http-shim" src tests README.md docs/guides`. Expected hits only in:
- `_retired_frameworks.py`
- the two NOTE comments
- `tests/test_retired_frameworks.py`
- the README note

- [ ] **Step 8: Stop without committing.** Report.

---

### Task 4: Retire the flag on npm

**Files:**
- Create: `typescript/src/retired-frameworks.ts`
- Modify: `typescript/src/project-detection.ts`: `export` on `MAX_SOURCE_FILES` (line 72), plus a new `AssistantsApiScan` interface
- Modify: `typescript/src/commands/scaffold.ts`: imports (lines 21-38), `printLines`, the explicit-framework branch of `resolveFramework`
- Modify: `typescript/src/adapters.ts:11`, `:567`
- Test: `typescript/tests/scaffoldCommand.test.ts`

**Interfaces:**
- Produces:
  - `AssistantsApiScan { readonly sites: readonly (readonly [string, number])[]; readonly truncated: boolean }` in `project-detection.ts`
  - `MAX_SOURCE_FILES` exported from `project-detection.ts`
  - `RETIRED_FRAMEWORKS: ReadonlySet<string>`, containing `openai-assistants` only
  - `retiredFrameworkError(key: string, command?: string): string[]`
  - `assistantsApiError(scan: AssistantsApiScan, command?: string): string[]`
  - `assistantsApiWarning(scan: AssistantsApiScan): string[]`
  - constants `ASSISTANTS_API_SHUTDOWN` and `ASSISTANTS_MIGRATION_URL`

- [ ] **Step 1: Write the failing tests.** In `typescript/tests/scaffoldCommand.test.ts`, add `PYTHON_ONLY_FRAMEWORKS` to the `../src/adapters.js` import list, and add:

```ts
import {
  ASSISTANTS_API_SHUTDOWN,
  ASSISTANTS_MIGRATION_URL,
  RETIRED_FRAMEWORKS,
  assistantsApiError,
  assistantsApiWarning,
  retiredFrameworkError,
} from "../src/retired-frameworks.js";
```

Append at the end of the file:

```ts
// ===========================================================================
// Retired frameworks (mirrors ../tests/test_retired_frameworks.py)
// ===========================================================================

describe("retired frameworks", () => {
  const base = {
    yes: true as const,
    name: "Probe",
    prompt: async (_q: string, d: string) => d,
  };
  const lines = (text: string): string[] => text.split("\n").map((l) => l.trim());

  it("offers a retired key nowhere", () => {
    for (const key of RETIRED_FRAMEWORKS) {
      expect(isSupportedFramework(key)).toBe(false);
      expect(Object.keys(PYTHON_ONLY_FRAMEWORKS)).not.toContain(key);
      expect(Object.values(PYTHON_ONLY_FRAMEWORKS)).not.toContain(key);
      expect(DETECTABLE_FRAMEWORKS).not.toContain(key);
    }
  });

  it("explains the Assistants API shutdown instead of sending Node users to pip", async () => {
    const root = makeProject({ "package.json": { name: "x" } });
    expect(await cmdInit({ ...base, cwd: root, framework: "OpenAI-Assistants" })).toBe(1);
    const out = lines(output());
    expect(out.some((l) => l.includes(ASSISTANTS_API_SHUTDOWN))).toBe(true);
    expect(out).toContain(
      'export const supportAgent = new Agent({ name: "support", prompt: { promptId: "pmpt_..." } });',
    );
    expect(out).toContain("gjallar init --framework openai-agents");
    expect(out).toContain("gjallar init --framework openai");
    expect(out).toContain("gjallar init --framework custom");
    expect(out).toContain(`OpenAI's migration guide: ${ASSISTANTS_MIGRATION_URL}`);
    expect(output()).not.toContain("pip install gjallar");
  });

  it("uses the caller's command", () => {
    const out = lines(retiredFrameworkError("openai-assistants", "npx gjallar init").join("\n"));
    expect(out).toContain("npx gjallar init --framework openai-agents");
  });

  it("lists dead call sites, then summarises", () => {
    const scan = {
      sites: Array.from({ length: 12 }, (_, i) => [`src/m${i + 1}.ts`, i + 1] as const),
      truncated: true,
    };
    const out = lines(assistantsApiError(scan).join("\n"));
    expect(out).toContain("src/m1.ts:1");
    expect(out).toContain("src/m10.ts:10");
    expect(out).not.toContain("src/m11.ts:11");
    expect(out).toContain("... and 2 more");
    expect(out.some((l) => l.includes("stopped after"))).toBe(true);
  });

  it("warns with each site", () => {
    const out = lines(assistantsApiWarning({ sites: [["old.ts", 3]], truncated: false }).join("\n"));
    expect(out).toContain("old.ts:3");
    expect(out.some((l) => l.includes(ASSISTANTS_API_SHUTDOWN))).toBe(true);
  });
});
```

- [ ] **Step 2: Run the tests; they must fail**

Run: `cd typescript && npx vitest run tests/scaffoldCommand.test.ts`
Expected: failure resolving `../src/retired-frameworks.js`.

- [ ] **Step 3: Add the shared type in `typescript/src/project-detection.ts`.** Change line 72 to `export const MAX_SOURCE_FILES = 200;`. Then, directly after that constant's declaration, add:

```ts
/**
 * Where a project still calls OpenAI's Assistants API: `[path relative to the
 * project root, POSIX separators; 1-based line]`, in scan order. `truncated`
 * means the file budget ran out first, so a short list is "not found in the
 * files read", never "not there". Port of Python's `AssistantsApiScan`.
 */
export interface AssistantsApiScan {
  readonly sites: readonly (readonly [string, number])[];
  readonly truncated: boolean;
}
```

- [ ] **Step 4: Create `typescript/src/retired-frameworks.ts`**

```ts
/**
 * Framework keys `gjallar init` no longer accepts, each with its reason.
 *
 * Port of the Python SDK's `_retired_frameworks.py`. An operator arriving from
 * old docs or a Python command gets an explanation and the way forward instead
 * of the flat "unknown framework" line. `resolveFramework` checks this table
 * before the Python-only redirect.
 *
 * `openai-assistants` was a Python-only key. OpenAI shut the Assistants API
 * down on 2026-08-26, so both SDKs retire it with the same facts, each with
 * its own ecosystem's recipe. Python also answers `http` (removed in 0.9.0,
 * before this port existed, never a Node key): see DESIGN.md, "Accepted
 * deviations".
 */

import { MAX_SOURCE_FILES } from "./project-detection.js";
import type { AssistantsApiScan } from "./project-detection.js";

export const ASSISTANTS_API_SHUTDOWN = "2026-08-26";
export const ASSISTANTS_MIGRATION_URL =
  "https://developers.openai.com/api/docs/assistants/migration";

/** Dead call sites listed before the rest are summarised as "... and N more". */
const MAX_LISTED_SITES = 10;

function assistantsWaysForward(command: string): string[] {
  return [
    "     Ways forward:",
    "",
    "     1. Rebuild the assistant as a Prompt in the OpenAI dashboard",
    "        (OpenAI's own migration path; old asst_ IDs cannot be reused),",
    "        then wrap it with the OpenAI Agents SDK (@openai/agents):",
    '          import { Agent } from "@openai/agents";',
    '          export const supportAgent = new Agent({ name: "support", prompt: { promptId: "pmpt_..." } });',
    `          ${command} --framework openai-agents`,
    "",
    "     2. Let the generated file be the whole agent, with no agent of",
    "        your own:",
    `          ${command} --framework openai`,
    "",
    "     3. Anything else:",
    `          ${command} --framework custom`,
    "",
    `     OpenAI's migration guide: ${ASSISTANTS_MIGRATION_URL}`,
  ];
}

function openaiAssistantsError(command: string): string[] {
  return [
    "  error: --framework openai-assistants was removed. OpenAI shut the",
    `  Assistants API down on ${ASSISTANTS_API_SHUTDOWN}, and every call the template`,
    "  made now returns 404, so an agent built on it can neither register",
    "  nor finish a task.",
    "",
    ...assistantsWaysForward(command),
  ];
}

const RETIRED: ReadonlyMap<string, (command: string) => string[]> = new Map([
  ["openai-assistants", openaiAssistantsError],
]);

export const RETIRED_FRAMEWORKS: ReadonlySet<string> = new Set(RETIRED.keys());

/** The explanation for a retired `--framework` key, one printed line per item. */
export function retiredFrameworkError(key: string, command = "gjallar init"): string[] {
  const render = RETIRED.get(key);
  if (render === undefined) throw new Error(`not a retired framework: ${key}`);
  return render(command);
}

function siteLines(scan: AssistantsApiScan): string[] {
  const lines = scan.sites
    .slice(0, MAX_LISTED_SITES)
    .map(([path, line]) => `       ${path}:${line}`);
  const hidden = scan.sites.length - MAX_LISTED_SITES;
  if (hidden > 0) lines.push(`       ... and ${hidden} more`);
  if (scan.truncated) {
    lines.push(`       (stopped after ${MAX_SOURCE_FILES} files; there may be more)`);
  }
  return lines;
}

/** Why `init` refuses a project whose only agent calls the Assistants API. */
export function assistantsApiError(scan: AssistantsApiScan, command = "gjallar init"): string[] {
  return [
    "  error: this project calls OpenAI's Assistants API, which OpenAI shut",
    `  down on ${ASSISTANTS_API_SHUTDOWN}. Those calls now return 404, so the agent`,
    "  is already down, and there is no gjallar template left to wrap it:",
    "",
    ...siteLines(scan),
    "",
    ...assistantsWaysForward(command),
  ];
}

/** Printed beside a live framework: these leftover lines will fail. */
export function assistantsApiWarning(scan: AssistantsApiScan): string[] {
  return [
    `  warning: OpenAI shut the Assistants API down on ${ASSISTANTS_API_SHUTDOWN};`,
    "  these lines still call it and now return 404:",
    ...siteLines(scan),
  ];
}
```

- [ ] **Step 5: Wire `typescript/src/commands/scaffold.ts` and trim `adapters.ts`**

In `scaffold.ts`, add after the `../templates.js` import:

```ts
import { RETIRED_FRAMEWORKS, retiredFrameworkError } from "../retired-frameworks.js";
```

After the `const FRAMEWORK_CHOICES = ...` line, add:

```ts
/** Print a pre-formatted block between blank lines. */
function printLines(lines: readonly string[]): void {
  print();
  for (const line of lines) print(line);
  print();
}
```

In `resolveFramework`, replace:

```ts
    const key = requested.toLowerCase();
    const pythonName = PYTHON_ONLY_FRAMEWORKS[key];
```

with:

```ts
    const key = requested.toLowerCase();
    if (RETIRED_FRAMEWORKS.has(key)) {
      printLines(retiredFrameworkError(key));
      return 1;
    }
    const pythonName = PYTHON_ONLY_FRAMEWORKS[key];
```

In `typescript/src/adapters.ts`, change line 11, ` * CrewAI, the Assistants API, Bedrock); wrapping those from Node is`, to ` * CrewAI, Bedrock); wrapping those from Node is`, and delete line 567, `  "openai-assistants": "openai-assistants",`.

- [ ] **Step 6: Run the tests; they must pass**

Run: `cd typescript && npm run typecheck && npx vitest run tests/scaffoldCommand.test.ts`
Expected: both pass.

- [ ] **Step 7: Stop without committing.** Report.

---

### Task 5: npm detection refuses or warns on dead Assistants calls; DESIGN.md

**Files:**
- Modify: `typescript/src/project-detection.ts`: `node:path` import (line 43), `stripCommentLines` (218-226), and `findAssistantsApiCalls` after `detectFrameworks`
- Modify: `typescript/src/commands/scaffold.ts`: imports and the detection branch of `resolveFramework`
- Modify: `typescript/DESIGN.md`: module map row after the `commands/scaffold.ts` row; a bullet under "Accepted deviations"
- Test: `typescript/tests/scaffoldCommand.test.ts`

**Interfaces:**
- Consumes: `AssistantsApiScan`, `MAX_SOURCE_FILES`, `assistantsApiError`, `assistantsApiWarning` and `printLines` from Task 4
- Produces: `findAssistantsApiCalls(root: string): AssistantsApiScan`

- [ ] **Step 1: Write the failing tests.** Add `MAX_SOURCE_FILES` and `findAssistantsApiCalls` to the `../src/project-detection.js` import list. Inside the `describe("retired frameworks", ...)` block from Task 4, add:

```ts
  it("refuses a project whose only agent is the Assistants API, naming the lines", async () => {
    const root = makeProject({
      "package.json": { name: "x", dependencies: { openai: "^4" } },
      "src/assistant.ts":
        'import OpenAI from "openai";\nconst client = new OpenAI();\nawait client.beta.threads.create();\n',
    });
    expect(await cmdInit({ ...base, cwd: root })).toBe(1);
    const out = lines(output());
    expect(out).toContain("src/assistant.ts:3");
    expect(out.some((l) => l.includes(ASSISTANTS_API_SHUTDOWN))).toBe(true);
    expect(out).toContain("gjallar init --framework openai-agents");
  });

  it("wraps the live framework and warns about leftover Assistants calls", async () => {
    const root = makeProject({
      "package.json": {
        name: "x",
        type: "module",
        dependencies: { openai: "^4", "@openai/agents": "^0.1" },
      },
      "old.ts": "await client.beta.assistants.create({});\n",
    });
    expect(await cmdInit({ ...base, cwd: root })).toBe(0);
    const out = lines(output());
    expect(out).toContain("detected: openai-agents");
    expect(out).toContain("old.ts:1");
  });

  it("honours an explicit framework without scanning", async () => {
    const root = makeProject({
      "package.json": { name: "x", type: "module", dependencies: { openai: "^4" } },
      "a.ts": "client.beta.threads.create();\n",
    });
    expect(await cmdInit({ ...base, cwd: root, framework: "custom" })).toBe(0);
    expect(output()).not.toContain("a.ts:1");
  });

  it("finds nothing without an openai dependency, and skips comment lines", () => {
    const noDep = makeProject({
      "package.json": { name: "x" },
      "a.ts": "client.beta.threads.create();\n",
    });
    expect(findAssistantsApiCalls(noDep)).toEqual({ sites: [], truncated: false });
    const commented = makeProject({
      "package.json": { name: "x", dependencies: { openai: "^4" } },
      "a.ts": "// was: client.beta.threads.create();\n",
    });
    expect(findAssistantsApiCalls(commented).sites).toEqual([]);
  });

  it("says when the file budget ran out", () => {
    const files: Record<string, string | object> = {
      "package.json": { name: "x", dependencies: { openai: "^4" } },
    };
    for (let i = 0; i <= MAX_SOURCE_FILES; i += 1) files[`f${i}.ts`] = "export {};\n";
    expect(findAssistantsApiCalls(makeProject(files)).truncated).toBe(true);
  });
```

- [ ] **Step 2: Run the tests; they must fail**

Run: `cd typescript && npx vitest run tests/scaffoldCommand.test.ts`
Expected: failures, since `findAssistantsApiCalls` is not exported yet.

- [ ] **Step 3: Implement the locator in `typescript/src/project-detection.ts`**

Change line 43 to `import { join, relative, sep } from "node:path";`.

Replace `stripCommentLines` (lines 218-226) with:

```ts
/** A line comment or JSDoc line; shared by import matching and the Assistants scan. */
function isCommentLine(line: string): boolean {
  const t = line.trimStart();
  return t.startsWith("//") || t.startsWith("*") || t.startsWith("/*");
}

function stripCommentLines(src: string): string {
  return src
    .split("\n")
    .filter((line) => !isCommentLine(line))
    .join("\n");
}
```

Keep the existing JSDoc above `stripCommentLines` unchanged. After the closing brace of `export function detectFrameworks`, add:

```ts
/**
 * The Assistants surface of an `openai` client (`client.beta.threads`, ...).
 * OpenAI shut the API down on 2026-08-26, so a match is dead code to report,
 * not a framework to detect.
 */
const ASSISTANTS_API_USAGE_RE = /\bbeta\.(?:threads|assistants)\b/;

/**
 * Every non-comment line under `root` that calls OpenAI's Assistants API.
 *
 * Port of Python's `find_assistants_api_calls`: an `openai` dependency AND
 * `beta.threads` / `beta.assistants` in source, recorded by line so `init` can
 * tell the operator which code is down. Same walk and budget as
 * {@link detectFrameworks}; any failure means "no signal".
 */
export function findAssistantsApiCalls(root: string): AssistantsApiScan {
  let deps: Set<string>;
  try {
    deps = collectDeps(root);
  } catch {
    logger.debug(`init: dependency collection failed under ${root}`);
    return { sites: [], truncated: false };
  }
  if (!deps.has("openai")) return { sites: [], truncated: false };

  const sites: [string, number][] = [];
  let truncated = false;
  let index = 0;
  // One file past the budget tells "stopped early" from "read them all".
  for (const path of iterSourceFiles(root, MAX_SOURCE_FILES + 1)) {
    if (index === MAX_SOURCE_FILES) {
      truncated = true;
      break;
    }
    index += 1;
    const text = safeReadText(path);
    if (text === null) continue;
    const rel = relative(root, path).split(sep).join("/");
    text.split("\n").forEach((line, i) => {
      if (!isCommentLine(line) && ASSISTANTS_API_USAGE_RE.test(line)) sites.push([rel, i + 1]);
    });
  }
  return { sites, truncated };
}
```

- [ ] **Step 4: Act on the scan in `typescript/src/commands/scaffold.ts`**

Change the Task 4 import to:

```ts
import {
  RETIRED_FRAMEWORKS,
  assistantsApiError,
  assistantsApiWarning,
  retiredFrameworkError,
} from "../retired-frameworks.js";
```

Add `findAssistantsApiCalls,` to the `../project-detection.js` import list.

In `resolveFramework`'s JSDoc, change `an exit code when we refuse to guess: unknown name, workspace root, or several frameworks detected at once.` to `an exit code when we refuse to guess: unknown or retired name, workspace root, several frameworks detected at once, or a project whose only agent calls the retired Assistants API.`

Replace:

```ts
  const detected = detectFrameworks(root).filter(
    (name): name is FrameworkId => isSupportedFramework(name) && !CHOOSE_ONLY_FRAMEWORKS.has(name),
  );
  if (detected.length === 1) {
```

with:

```ts
  const detected = detectFrameworks(root).filter(
    (name): name is FrameworkId => isSupportedFramework(name) && !CHOOSE_ONLY_FRAMEWORKS.has(name),
  );
  const deadCalls = findAssistantsApiCalls(root);
  if (deadCalls.sites.length > 0 && detected.length === 0) {
    // The only agent here calls an API OpenAI removed. Wrapping it in
    // `custom` would hide that the operator's agent is already down.
    printLines(assistantsApiError(deadCalls));
    return 1;
  }
  if (deadCalls.sites.length > 0) printLines(assistantsApiWarning(deadCalls));
  if (detected.length === 1) {
```

- [ ] **Step 5: Record the contract in `typescript/DESIGN.md`**

Directly after the module-map row that starts `| \`commands/scaffold.ts\`, \`project-detection.ts\`, \`adapters.ts\``, add:

```
| `retired-frameworks.ts` | `_retired_frameworks.py` | the `--framework` keys `init` no longer accepts, and why: `openai-assistants` (OpenAI shut the Assistants API down on 2026-08-26), plus the refusal and warning for projects that still call it (`findAssistantsApiCalls` in `project-detection.ts`) |
```

Directly after `These are intentional and do not affect conformant Gjallar traffic:` under "Accepted deviations", add:

```
- **`--framework http` is explained only by Python.** Python removed it in
  0.9.0, before this port existed, and still answers it with a migration
  message; it was never a Node key, so Node gives the generic
  unknown-framework line. `openai-assistants` is retired in both, with the
  same facts and each ecosystem's own recipe (`prompt={"id": ...}` in
  Python, `prompt: { promptId }` in Node).
```

- [ ] **Step 6: Run the whole npm gate**

Run: `cd typescript && npm run typecheck && npm test && npm run build`
Expected: all pass.

- [ ] **Step 7: Stop without committing.** Report.

---

### Task 6: Full verification, both SDKs

- [ ] **Step 1: Run the suites and linters.** `.venv/bin/python -m pytest tests/ -q && .venv/bin/ruff check . && .venv/bin/ruff format --check .`, then `cd typescript && npm run typecheck && npm test && npm run build`. Compare the pass counts with the Setup baseline and account for every added or removed test.

- [ ] **Step 2: Run the real CLIs in a scratch directory.** Run `node typescript/dist/cli.js init --help` first to confirm the Node flag names.

```bash
W=/Users/mattyu/AgentHub/gjallar-sdk/.claude/worktrees/happy-fermat-de8fbb
S=$(mktemp -d) && cd "$S"
$W/.venv/bin/python -m gjallar init --framework http --name X --dry-run; echo "exit $?"
$W/.venv/bin/python -m gjallar init --framework openai-assistants --name X --dry-run; echo "exit $?"
node $W/typescript/dist/cli.js init --framework openai-assistants --name X --dry-run --yes; echo "exit $?"
printf 'openai>=1.50\n' > requirements.txt && printf 'client.beta.threads.create()\n' > a.py
$W/.venv/bin/python -m gjallar init --name X --dry-run; echo "exit $?"
ls -A
```

Expected: each `exit` prints `1`, with the http message, the shutdown message (twice) and `a.py:1` respectively. `ls -A` shows only `a.py` and `requirements.txt`.

- [ ] **Step 3: Run the cross-language gate (repo CLAUDE.md).** No wire code changed, so it should pass as before. Confirm in the script's header that it runs the Node agent from its own `typescript/` directory, then run the worktree's copy:

```bash
cd /Users/mattyu/AgentHub/gjallar-api && SUPABASE_URL=https://stub.supabase.co SUPABASE_SERVICE_KEY=stub \
  OPENAI_API_KEY=stub ANTHROPIC_API_KEY=stub \
  .venv/bin/python /Users/mattyu/AgentHub/gjallar-sdk/.claude/worktrees/happy-fermat-de8fbb/typescript/scripts/cross_check.py
```

- [ ] **Step 4: Confirm the change's scope.** Run `git status --short && git diff --stat`. Expected: only the files in the File Structure table, plus this plan. `pyproject.toml`, `src/gjallar/__init__.py`, `typescript/package.json`, `typescript/package-lock.json`, `typescript/src/index.ts` and `CHANGELOG.md` are untouched.

---

### Task 7: Hand off to the 0.31.0 session and report to the owner (no commit)

- [ ] **Step 1: Message the 0.31.0 session** (`uds:/tmp/cc-socks/46190.sock`, or find it with ListAgents) with three things: the file list from Task 6 Step 4; the integration notes below; and the CHANGELOG paragraph below.

Integration notes:
- Drop `_NO_EVALUATOR_BY_DESIGN` from `tests/test_scaffold.py`, together with its four prose notes: the design note near `_adapter_sources.py:39`, README "After init" step 3, `07-existing-agents.md:60`, and its own CHANGELOG lines.
- Expect overlaps in `_adapter_sources.py`, `adapters.py`, `README.md`, `07-existing-agents.md`, `tests/test_cli.py:968` and `typescript/src/adapters.ts`.

CHANGELOG paragraph:

```
### Removed: `--framework openai-assistants` — OpenAI shut the Assistants API down

OpenAI shut the Assistants API down on 2026-08-26, and every call the
`openai-assistants` template made (`beta.threads` runs) now returns 404: an
agent built on it could neither register nor finish a task. The key is gone
from both SDKs. Asking for it — or running `init` in a project whose only
agent still calls `beta.threads` / `beta.assistants` — now stops with the
shutdown date, the lines that still make those calls, and the way forward:
rebuild the assistant as a Prompt in the OpenAI dashboard and wrap it with
`--framework openai-agents` (`Agent(name=..., prompt={"id": "pmpt_..."})`;
in Node, `prompt: { promptId }`), or use `openai` / `custom`. Beside a live
framework, those lines are listed as a warning instead. Files generated from
the old template cannot be revived by any release.

`--framework http`'s migration message now reaches the operator: argparse
`choices` had been rejecting the flag with "invalid choice" before the
message could run. `--framework` now takes any value and the validator
answers it, which also makes the key case-insensitive, as it already was in
Node. The message's guide path is corrected to
`docs/protocols/GJALLAR-migration-http-shim.md`.
```

- [ ] **Step 2: Report to the owner.** Cover what changed, the gate output, and what is not done: the sibling-repo docs are separate task cards, and commit, push and release all wait for the owner's go-ahead.
