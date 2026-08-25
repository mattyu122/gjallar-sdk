"""Harness-aware wrap templates + new code-SDK targets (wrap on-ramp)."""

from __future__ import annotations

import ast
import pathlib
import tempfile

import pytest

from gjallar.adapters import ADAPTER_TEMPLATES, render_actions_literal


def _render(framework: str) -> str:
    template = ADAPTER_TEMPLATES[framework][0]
    return template.format(
        name=repr("Bella"),
        name_slug="bella",
        description=repr("An agent"),
        industry=repr("restaurant"),
        actions_block=render_actions_literal(["reservations", "menu"]),
        agent_import_block="# TODO: import your agent\nmy_agent = None",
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
    from gjallar.wrap_detection import detect_frameworks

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


def test_detect_claude_agent_sdk():
    from gjallar.wrap_detection import detect_frameworks

    d = pathlib.Path(tempfile.mkdtemp())
    (d / "main.py").write_text("from claude_agent_sdk import query\n")
    assert "claude-agent-sdk" in detect_frameworks(d)
