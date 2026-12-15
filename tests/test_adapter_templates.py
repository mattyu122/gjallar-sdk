"""The adapter templates: harness-aware forwarding, and the provider-backed ones."""

from __future__ import annotations

import ast
import pathlib
import runpy
import sys
import tempfile

import pytest

from gjallar.adapters import (
    ADAPTER_TEMPLATES,
    render_actions_literal,
    render_system_kwarg,
)


def _render(framework: str) -> str:
    template = ADAPTER_TEMPLATES[framework][0]
    return template.format(
        name=repr("Bella"),
        name_slug="bella",
        description=repr("An agent"),
        industry=repr("restaurant"),
        actions_block=render_actions_literal(["reservations", "menu"]),
        agent_import_block="# TODO: import your agent\nmy_agent = None",
        system_block=render_system_kwarg(None, "Bella"),
    )


# --- Task 1: every template is harness-aware ---------------------------------


@pytest.mark.parametrize("framework", sorted(ADAPTER_TEMPLATES))
def test_every_template_is_harness_aware_and_parses(framework: str):
    src = _render(framework)
    ast.parse(src)  # rendered output must be valid Python
    assert "define_agent(" in src
    assert "GJALLAR_PUBLIC_URL" in src
    assert "brain=" in src
    assert "\nserve(" not in src  # no top-level serve() call left
    assert "agent.run(port=int(os.environ.get(" in src


# --- Task 2: OpenAI Agents SDK target ---------------------------------------


def test_openai_agents_target_renders_and_uses_runner():
    src = _render("openai-agents")
    ast.parse(src)
    assert "from agents import" in src
    assert "Runner.run(" in src
    assert "final_output" in src


def test_detect_openai_agents():
    from gjallar.project_detection import detect_frameworks

    d = pathlib.Path(tempfile.mkdtemp())
    (d / "main.py").write_text("from agents import Agent, Runner\nagent = Agent(name='x')\n")
    assert "openai-agents" in detect_frameworks(d)


# --- Task 3: Claude Agent SDK target ----------------------------------------


def test_claude_agent_sdk_target_renders_and_collects_text():
    src = _render("claude-agent-sdk")
    ast.parse(src)
    assert "from claude_agent_sdk import" in src
    assert "query(prompt=" in src
    assert "TextBlock" in src


def test_claude_agent_sdk_brain_runs_the_operators_options():
    """The brain must run the operator's agent, not a stock Claude Code session.

    A Claude Agent SDK agent is its ``ClaudeAgentOptions``: system prompt,
    tools, MCP servers, model. The template had the operator import it as
    ``my_agent`` and then called ``query(prompt=message)`` without it, so every
    request ran Claude Code's defaults and none of that configuration.

    Only the brain's ``query()`` is checked: another one in the file may rightly
    build options of its own. And ``my_agent`` has to reach its ``options=``,
    not be the whole expression, so the operator's options with a default
    added still count as the operator's agent.
    """
    from gjallar.adapters import render_adapter_source

    tree = ast.parse(
        render_adapter_source(
            "claude-agent-sdk",
            name="Bella",
            description="An agent",
            capabilities=["reservations"],
            industry="restaurant",
            system_prompt=None,
        )
    )
    define = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "define_agent"
    )
    brain = {kw.arg: kw.value for kw in define.keywords}["brain"]
    handler = next(
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == brain.id
    )
    calls = [
        node
        for node in ast.walk(handler)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "query"
    ]
    assert len(calls) == 1, [ast.unparse(call) for call in calls]
    options = {kw.arg: kw.value for kw in calls[0].keywords}.get("options")
    assert options is not None and any(
        isinstance(node, ast.Name) and node.id == "my_agent" for node in ast.walk(options)
    ), f"the brain runs a default session: {ast.unparse(calls[0])}"


def test_claude_agent_sdk_import_todo_asks_for_its_options():
    """The import TODO must ask for what the brain hands to ``query()``.

    With no entry of its own the framework fell through to the ``custom``
    block, "point this import at your existing agent", and the Claude Agent SDK
    has no agent object to point at: its agent is a ``ClaudeAgentOptions``.
    """
    from gjallar.cli import _render_agent_import_block

    block = _render_agent_import_block("claude-agent-sdk")
    assert block != _render_agent_import_block("custom"), (
        "claude-agent-sdk fell through to the custom import block; add its own "
        "entry to _adapter_blocks._AGENT_IMPORT_FALLBACK_BLOCKS."
    )
    assert "ClaudeAgentOptions" in block


def test_detect_claude_agent_sdk():
    from gjallar.project_detection import detect_frameworks

    d = pathlib.Path(tempfile.mkdtemp())
    (d / "main.py").write_text("from claude_agent_sdk import query\n")
    assert "claude-agent-sdk" in detect_frameworks(d)


# --- OpenRouter target -------------------------------------------------------


def test_openrouter_in_supported_frameworks():
    from gjallar.adapters import SUPPORTED_FRAMEWORKS

    assert "openrouter" in SUPPORTED_FRAMEWORKS


def test_openrouter_target_renders_and_points_openai_at_openrouter():
    """The template productizes the documented base_url trick: gjallar's own
    httpx-based ``openai()`` handler aimed at OpenRouter's OpenAI-compatible
    endpoint. Pin the endpoint, the env var, and the handler wiring."""
    src = _render("openrouter")
    ast.parse(src)
    assert "from gjallar import Action, define_agent, openai" in src
    assert 'base_url="https://openrouter.ai/api/v1"' in src
    assert 'os.environ["OPENROUTER_API_KEY"]' in src
    assert "brain=handler" in src


def test_openrouter_model_is_an_editable_module_constant():
    """The model must be a module-level constant an operator can swap for any
    OpenRouter model id — not a string buried inside the openai() call."""
    src = _render("openrouter")
    assert 'OPENROUTER_MODEL = "anthropic/claude-sonnet-4.5"' in src
    assert "model=OPENROUTER_MODEL" in src


def test_openrouter_target_declares_no_extra_pip_deps():
    """The brain is gjallar's own httpx-based openai() handler and httpx is
    already a core dependency. A non-empty tuple here would make init append
    a requirement the generated file never imports."""
    _template, filename, extra_deps = ADAPTER_TEMPLATES["openrouter"]
    assert filename == "gjallar_deploy.py"
    assert extra_deps == ()


@pytest.mark.parametrize("framework", ["openrouter", "anthropic", "openai"])
def test_provider_backed_rendered_import_block_has_no_placeholder_import(framework):
    """Unlike the forwarding targets, the provider-backed ones have no existing
    agent to import — the generated file is already complete. The real
    pipeline block must therefore be import-safe as generated: a YOUR_MODULE
    placeholder would crash an otherwise runnable file at import time.

    Each needs its own entry in ``_adapter_blocks._AGENT_IMPORT_FALLBACK_BLOCKS``
    (the API-key TODO); falling through to the ``custom`` block is the bug."""
    from gjallar.cli import _render_agent_import_block

    block = _render_agent_import_block(framework)
    assert "YOUR_MODULE" not in block, (
        f"{framework} fell through to the custom import block; add its own "
        f"API-key TODO block to _adapter_blocks._AGENT_IMPORT_FALLBACK_BLOCKS."
    )
    assert "TODO (1 of 2)" in block
    ast.parse(block)  # bootstrap + comments must stand alone as valid Python


@pytest.mark.parametrize("framework", ["openrouter", "anthropic", "openai"])
def test_provider_backed_full_render_is_runnable_as_generated(framework):
    """The file ``gjallar init --framework <provider>`` writes must import
    nothing that does not exist."""
    from gjallar.adapters import render_adapter_source

    src = render_adapter_source(
        framework,
        name="Bella",
        description="An agent",
        capabilities=["reservations"],
        industry="restaurant",
        system_prompt=None,
    )
    ast.parse(src)
    assert "YOUR_MODULE" not in src
    assert "TODO (1 of 2)" in src
    assert "TODO (2 of 2)" in src


def test_openrouter_full_pipeline_render_is_valid_and_complete():
    """Render exactly what ``gjallar init --framework openrouter`` writes
    (real import block, not a test stand-in) and confirm it parses with no
    placeholder import left behind."""
    from gjallar.cli import _render_agent_import_block

    template = ADAPTER_TEMPLATES["openrouter"][0]
    src = template.format(
        name=repr("Bella"),
        name_slug="bella",
        description=repr("An agent"),
        industry=repr("restaurant"),
        actions_block=render_actions_literal(["reservations", "menu"]),
        agent_import_block=_render_agent_import_block("openrouter"),
        system_block=render_system_kwarg(None, "Bella"),
    )
    ast.parse(src)
    assert "YOUR_MODULE" not in src
    # TODO numbering stays coherent even without an import TODO: the API-key
    # TODO is (1 of 2), the first Action's copy is (2 of 2). The system-prompt
    # placeholder is deliberately NOT numbered — it is a value the operator
    # still owes (``init``'s "TODO:" convention), not a structural edit, so
    # adding it must not renumber the two that are.
    assert "TODO (1 of 2)" in src
    assert "TODO (2 of 2)" in src
    assert "TODO (3 of 3)" not in src
    assert 'system="TODO: You are Bella.' in src


def test_openrouter_is_not_auto_detected():
    """OpenRouter is a model provider, not a project shape — a project that
    merely calls OpenRouter must not trip detection (a LangGraph or CrewAI
    agent using OpenRouter as its LLM would otherwise degrade from clean
    single-framework detection into a spurious ambiguity error)."""
    from gjallar.project_detection import detect_frameworks

    d = pathlib.Path(tempfile.mkdtemp())
    (d / "main.py").write_text(
        "import os\n"
        "import httpx\n"
        'BASE = "https://openrouter.ai/api/v1"\n'
        'KEY = os.environ["OPENROUTER_API_KEY"]\n'
    )
    assert detect_frameworks(d) == []


# --- The operator's agent import ----------------------------------------------


def _scaffold_source(framework: str) -> str:
    """The file ``gjallar init --framework <framework>`` writes."""
    from gjallar.adapters import render_adapter_source

    return render_adapter_source(
        framework,
        name="Bella",
        description="An agent",
        capabilities=["reservations"],
        industry="restaurant",
        system_prompt=None,
    )


def _imports_my_agent(tree: ast.Module) -> bool:
    """Whether a live import binds ``my_agent``; a commented-out one is not in the tree."""
    return any(
        (alias.asname or alias.name) == "my_agent"
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    )


def _where_my_agent_is_read(tree: ast.Module) -> set[str]:
    """The top-level function reading ``my_agent``, or ``"<module>"`` for a
    top-level statement: google-adk builds its Runner there, once."""
    return {
        stmt.name if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef) else "<module>"
        for stmt in tree.body
        for node in ast.walk(stmt)
        if isinstance(node, ast.Name) and node.id == "my_agent" and isinstance(node.ctx, ast.Load)
    }


def test_every_framework_has_its_own_import_block():
    """A framework with no entry got ``custom``'s "point this import at your
    existing agent", and nothing said so: openai-agents and claude-agent-sdk
    both shipped that way. An entry a removed framework left behind is dead
    text."""
    from gjallar._adapter_blocks import _AGENT_IMPORT_FALLBACK_BLOCKS

    assert set(_AGENT_IMPORT_FALLBACK_BLOCKS) == set(ADAPTER_TEMPLATES)


@pytest.mark.parametrize("framework", sorted(ADAPTER_TEMPLATES))
def test_the_agent_the_operator_imports_is_the_one_tasks_run_on(framework):
    """A live ``my_agent`` import is an edit the file will not start without,
    so the file must use what it imports — on a task, not only in ``ask()``,
    which answers Gjallar's self-evaluation and never a task.

    bedrock invokes the agent its environment names, custom echoes until the
    operator writes a handler, and claude-agent-sdk called ``query()`` without
    its options: each made the operator point the import at something, then
    never read it.
    """
    tree = ast.parse(_scaffold_source(framework))
    if _imports_my_agent(tree):
        assert _where_my_agent_is_read(tree) - {"ask"}, (
            f"{framework} imports my_agent but no task ever reaches it"
        )


@pytest.mark.parametrize("framework", sorted(ADAPTER_TEMPLATES))
def test_a_scaffold_that_reads_the_agent_imports_it(framework):
    """The converse, and the reason the placeholder import is live at all: a
    file that needs the agent stops at start-up on ``YOUR_MODULE`` rather than
    answering its first task with ``NameError: my_agent``. A commented-out
    import, custom's, is right only where nothing reads ``my_agent``."""
    tree = ast.parse(_scaffold_source(framework))
    if _where_my_agent_is_read(tree):
        assert _imports_my_agent(tree), f"{framework} reads my_agent but never imports it"


def test_an_unedited_custom_scaffold_starts_and_echoes(tmp_path, monkeypatch):
    """custom's handler echoes until the operator writes one, so the file must
    run as generated, and answer a task through its own server. Its placeholder
    import was live and raised ``ModuleNotFoundError: No module named
    'YOUR_MODULE'`` before there was anything to point it at; the npm scaffold
    has always commented it out. Called directly, the handler echoed fine, and
    every real task failed: through the server the echo carried the SDK's own
    instruction, whose example line read as a malformed request."""
    from fastapi.testclient import TestClient

    from gjallar.needs import INSTRUCTION_BLOCK

    entry = tmp_path / "gjallar_deploy.py"
    entry.write_text(_scaffold_source("custom"))
    # The file's import bootstrap puts its own directory on sys.path.
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delenv("GJALLAR_PUBLIC_URL", raising=False)

    scaffold = runpy.run_path(str(entry))  # not as __main__, so it does not serve
    client = TestClient(scaffold["agent"].create_app())

    sent = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "SendMessage",
            "params": {
                "message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "hello"}]}
            },
        },
    ).json()
    task = sent["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED", sent
    reply = task["artifacts"][0]["parts"][0]["text"]
    assert reply.endswith("hello")
    assert INSTRUCTION_BLOCK not in reply

    direct = client.post("/a2a", json={"message": "hello"})
    assert direct.status_code == 200, direct.text
    assert direct.json()["response"].endswith("hello")


def test_bedrock_import_todo_is_the_agent_id_it_invokes():
    """The handler invokes the agent ``BEDROCK_AGENT_ID`` names, so that id is
    the edit, and there is no Python object to import. The TODO asked for
    "your Bedrock AgentCore config" through a live placeholder import the file
    never read."""
    from gjallar.cli import _render_agent_import_block

    block = _render_agent_import_block("bedrock")
    assert "TODO (1 of 2)" in block
    assert "BEDROCK_AGENT_ID" in block
    assert "YOUR_MODULE" not in block
    ast.parse(block)


def test_openai_agents_import_todo_asks_for_an_openai_agents_sdk_agent():
    """With no entry of its own the framework fell through to ``custom``'s
    "your existing agent"; npm's names the OpenAI Agents SDK agent."""
    from gjallar.cli import _render_agent_import_block

    assert "OpenAI Agents SDK agent" in _render_agent_import_block("openai-agents")
